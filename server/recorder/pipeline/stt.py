"""faster-whisper wrapper + filters for Whisper's classic failure modes on noise."""

from __future__ import annotations

import gc
import logging
import time
from dataclasses import dataclass

import numpy as np

from recorder.config import SttCfg

log = logging.getLogger(__name__)


@dataclass
class Sentence:
    start_s: float
    end_s: float
    text: str
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    words: list[dict] | None = None


def drop_reason(sentence: Sentence, cfg: SttCfg) -> str | None:
    text = sentence.text.strip()
    if not text:
        return "empty"
    if sentence.no_speech_prob is not None and sentence.no_speech_prob > cfg.max_no_speech_prob:
        return "no_speech"
    if sentence.avg_logprob is not None and sentence.avg_logprob < cfg.min_avg_logprob:
        return "low_logprob"
    lowered = text.lower()
    if any(item.lower() in lowered for item in cfg.hallucination_blocklist):
        return "blocklist"
    return None


def stt_params(cfg: SttCfg) -> dict:
    return cfg.model_dump(exclude={"download_root"})


class Transcriber:
    def __init__(self, cfg: SttCfg):
        self.cfg = cfg
        self._model = None

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def load(self) -> None:
        if self._model is not None:
            return
        from faster_whisper import WhisperModel  # heavy import, worker only

        started = time.monotonic()
        self._model = WhisperModel(
            self.cfg.model,
            device=self.cfg.device,
            compute_type=self.cfg.compute_type,
            cpu_threads=self.cfg.cpu_threads,
            download_root=self.cfg.download_root,
        )
        log.info("whisper %s loaded on %s in %.1fs", self.cfg.model, self.cfg.device, time.monotonic() - started)

    def unload(self) -> None:
        if self._model is not None:
            self._model = None
            gc.collect()
            log.info("whisper unloaded")

    def transcribe(self, audio: np.ndarray) -> tuple[list[Sentence], dict]:
        self.load()
        cfg = self.cfg
        segments, info = self._model.transcribe(
            audio,
            language=cfg.language,
            beam_size=cfg.beam_size,
            vad_filter=cfg.vad_filter,
            vad_parameters={"min_silence_duration_ms": cfg.vad_min_silence_ms},
            word_timestamps=cfg.word_timestamps,
            condition_on_previous_text=cfg.condition_on_previous_text,
        )
        sentences = []
        for seg in segments:  # generator: decoding happens here
            words = None
            if seg.words:
                words = [
                    {"s": round(w.start, 2), "e": round(w.end, 2), "w": w.word, "p": round(w.probability, 3)}
                    for w in seg.words
                ]
            sentences.append(
                Sentence(seg.start, seg.end, seg.text.strip(), seg.avg_logprob, seg.no_speech_prob, words)
            )
        kept, dropped = [], {}
        for sentence in sentences:
            reason = drop_reason(sentence, cfg)
            if reason:
                dropped[reason] = dropped.get(reason, 0) + 1
            else:
                kept.append(sentence)
        stats = {
            "language": info.language,
            "audio_s": round(info.duration, 2),
            "speech_s": round(getattr(info, "duration_after_vad", info.duration), 2),
            "sentences": len(sentences),
            "dropped": dropped,
        }
        return kept, stats
