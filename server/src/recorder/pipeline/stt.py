"""Speech to text with faster-whisper, and filters for what Whisper makes up on noise."""

from __future__ import annotations

import logging
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np
import numpy.typing as npt

from ..config import SttCfg

log = logging.getLogger(__name__)

Audio = npt.NDArray[np.float32]
SAMPLE_RATE = 16_000  # what both Whisper and pyannote expect


@dataclass(frozen=True)
class Word:
    text: str
    start_s: float
    end_s: float
    glued: bool = False  # written without a space before it, like "'école" after "l"


@dataclass(frozen=True)
class Sentence:
    """Times are seconds into the audio given to the transcriber."""

    text: str
    start_s: float
    end_s: float
    avg_logprob: float = 0.0
    no_speech_prob: float = 0.0
    words: list[Word] = field(default_factory=list)
    slot: int | None = None  # who speaks, see diarization.py


class SpeechToText(Protocol):
    def load(self) -> None: ...

    def transcribe(self, audio: Audio) -> list[Sentence]: ...


def comparable(text: str) -> str:
    return text.casefold().replace("\N{RIGHT SINGLE QUOTATION MARK}", "'")


def drop_reason(sentence: Sentence, cfg: SttCfg) -> str | None:
    """Why this sentence is probably not something that was said, or None to keep it."""
    text = comparable(sentence.text)
    if not text.strip():
        return "empty"
    if sentence.no_speech_prob > cfg.max_no_speech_prob:
        return "no_speech"
    if sentence.avg_logprob < cfg.min_avg_logprob:
        return "low_logprob"
    if any(comparable(phrase) in text for phrase in cfg.hallucination_blocklist):
        return "blocklist"
    return None


def hint(vocabulary: list[str]) -> str | None:
    """Whisper imitates the style of its hint: without the full stop, it stops punctuating."""
    return ", ".join(vocabulary) + "." if vocabulary else None


class WhisperTranscriber:
    def __init__(self, cfg: SttCfg, handoff: bool = False) -> None:
        self.cfg = cfg
        self.handoff = handoff  # leave the GPU to the other models between two windows
        self._model: Any = None

    def load(self) -> None:
        """Downloads the model the first time (into HF_HOME)."""
        if self._model is not None:
            return
        from faster_whisper import WhisperModel  # only installed with the `worker` extra

        started = time.monotonic()
        self._model = WhisperModel(
            self.cfg.model,
            device=self.cfg.device,
            compute_type=self.cfg.compute_type,
            cpu_threads=self.cfg.cpu_threads,
        )
        self._leave_gpu()
        log.info("%s loaded on %s in %.1f s", self.cfg.model, self.cfg.device, time.monotonic() - started)

    def transcribe(self, audio: Audio) -> list[Sentence]:
        self.load()
        if self.handoff:
            self._model.model.load_model()
        try:
            return self._transcribe(audio)
        finally:
            self._leave_gpu()

    def _leave_gpu(self) -> None:
        if self.handoff:
            self._model.model.unload_model(to_cpu=True)  # kept in RAM: coming back takes less than a second

    def _transcribe(self, audio: Audio) -> list[Sentence]:
        segments, _ = self._model.transcribe(
            audio,
            language=self.cfg.language,
            hotwords=hint(self.cfg.vocabulary),
            beam_size=self.cfg.beam_size,
            vad_filter=self.cfg.vad_filter,
            vad_parameters={"min_silence_duration_ms": self.cfg.vad_min_silence_ms},
            word_timestamps=self.cfg.word_timestamps,
            condition_on_previous_text=self.cfg.condition_on_previous_text,
        )
        kept: list[Sentence] = []
        dropped: Counter[str] = Counter()
        for segment in segments:  # a generator: the work happens here
            sentence = Sentence(
                text=segment.text.strip(),
                start_s=segment.start,
                end_s=segment.end,
                avg_logprob=segment.avg_logprob,
                no_speech_prob=segment.no_speech_prob,
                words=[
                    Word(word.word.strip(), word.start, word.end, glued=not word.word.startswith(" "))
                    for word in segment.words or []
                ],
            )
            reason = drop_reason(sentence, self.cfg)
            if reason:
                dropped[reason] += 1
            else:
                kept.append(sentence)
        if dropped:
            log.info("sentences dropped: %s", dict(dropped))
        return kept
