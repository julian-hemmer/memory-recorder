"""Who speaks when: pyannote on a window's audio, then each word of the transcript goes to a speaker.

Speakers are numbered within one window (`utterances.speaker_slot`): slot 0 of the next window can be someone else.
voices.py compares their embeddings to find who they are.
"""

from __future__ import annotations

import logging
import os
import time
import warnings
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import groupby
from typing import Any, Protocol

import numpy as np

from ..config import DiarizationCfg
from .stt import SAMPLE_RATE, Audio, Sentence, Word

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Turn:
    """Times are seconds into the audio given to the diarizer."""

    start_s: float
    end_s: float
    slot: int


@dataclass(frozen=True)
class Speaker:
    """One of the voices in the audio. The embedding is a vector that is close to others of the same person."""

    slot: int
    speech_s: float
    embedding: list[float]


@dataclass(frozen=True)
class Diarization:
    turns: list[Turn]
    speakers: list[Speaker] = field(default_factory=list)  # without those whose voice could not be analysed


class Diarizer(Protocol):
    @property
    def model(self) -> str:
        """Only embeddings of the same model can be compared."""

    def diarize(self, audio: Audio) -> Diarization: ...


def closest_slot(start_s: float, end_s: float, turns: Sequence[Turn]) -> int:
    """Who speaks the most between these times, or else the closest speaker: Whisper's times are a little off."""

    def closeness(turn: Turn) -> float:
        """The overlap in seconds; negative, the silence in between."""
        return min(end_s, turn.end_s) - max(start_s, turn.start_s)

    return max(turns, key=closeness).slot


def text_of(words: Sequence[Word]) -> str:
    return "".join(word.text if word.glued else f" {word.text}" for word in words).strip()


def split_by_speaker(sentence: Sentence, turns: Sequence[Turn]) -> list[Sentence]:
    """Cut a sentence where the speaker changes, and write down who says each piece."""
    if not turns:
        return [sentence]
    if not sentence.words:
        return [replace(sentence, slot=closest_slot(sentence.start_s, sentence.end_s, turns))]
    slots: list[int] = []
    for word in sentence.words:
        # "l" and "'école" are two words for Whisper, but nobody changes in between.
        slots.append(slots[-1] if word.glued and slots else closest_slot(word.start_s, word.end_s, turns))
    if len(set(slots)) == 1:
        return [replace(sentence, slot=slots[0])]
    pieces = []
    for slot, pairs in groupby(zip(slots, sentence.words, strict=True), key=lambda pair: pair[0]):
        words = [word for _, word in pairs]
        pieces.append(
            replace(
                sentence,
                text=text_of(words),
                start_s=words[0].start_s,
                end_s=words[-1].end_s,
                words=words,
                slot=slot,
            )
        )
    return pieces


def assign_speakers(sentences: Sequence[Sentence], turns: Sequence[Turn]) -> list[Sentence]:
    return [piece for sentence in sentences for piece in split_by_speaker(sentence, turns)]


def speakers_of(turns: Sequence[Turn], embeddings: Mapping[int, Any]) -> list[Speaker]:
    """`embeddings` by slot. pyannote gives zeros or NaN for a voice it heard too little of."""
    return [
        Speaker(slot, sum(turn.end_s - turn.start_s for turn in turns if turn.slot == slot), embedding.tolist())
        for slot, embedding in sorted(embeddings.items())
        if np.isfinite(embedding).all() and np.any(embedding)
    ]


class PyannoteDiarizer:
    def __init__(self, cfg: DiarizationCfg, handoff: bool = False) -> None:
        self.cfg = cfg
        self.handoff = handoff  # leave the GPU to the other models between two windows
        self._pipeline: Any = None

    @property
    def model(self) -> str:
        return self.cfg.pipeline

    def load(self) -> None:
        """Downloads the model the first time (into HF_HOME, with HF_TOKEN), then never uses the network again."""
        if self._pipeline is not None:
            return
        os.environ["PYANNOTE_METRICS_ENABLED"] = "0"  # otherwise pyannote reports each use to its authors
        # Only installed with the `worker` extra
        from huggingface_hub import snapshot_download
        from huggingface_hub.errors import LocalEntryNotFoundError

        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message=r"\s*torchcodec")  # reads audio files; ours is in memory
            from pyannote.audio import Pipeline
        import torch

        torch.set_num_threads(self.cfg.cpu_threads)
        started = time.monotonic()
        try:
            path = snapshot_download(self.cfg.pipeline, local_files_only=True)
        except LocalEntryNotFoundError:  # never downloaded, or not completely
            path = snapshot_download(self.cfg.pipeline)
        pipeline = Pipeline.from_pretrained(path)
        pipeline.embedding_batch_size = self.cfg.batch_size
        if not self.handoff:
            self._move(pipeline, self.cfg.device)
        self._pipeline = pipeline
        log.info("%s loaded in %.1f s", self.cfg.pipeline, time.monotonic() - started)

    def diarize(self, audio: Audio) -> Diarization:
        self.load()
        import torch

        if self.handoff:
            self._move(self._pipeline, self.cfg.device)
        try:
            output = self._pipeline(
                {"waveform": torch.from_numpy(audio).unsqueeze(0), "sample_rate": SAMPLE_RATE},
                min_speakers=self.cfg.min_speakers,
                max_speakers=self.cfg.max_speakers,
            )
        finally:
            if self.handoff:
                self._move(self._pipeline, "cpu")
                torch.cuda.empty_cache()
        slots: dict[str, int] = {}  # numbered in the order they first speak
        turns = [
            Turn(segment.start, segment.end, slots.setdefault(speaker, len(slots)))
            # "exclusive": one speaker at a time, since a word of the transcript has only one
            for segment, _, speaker in output.exclusive_speaker_diarization.itertracks(yield_label=True)
        ]
        embeddings = {
            slots[speaker]: embedding
            for speaker, embedding in zip(output.speaker_diarization.labels(), output.speaker_embeddings, strict=True)
            if speaker in slots  # otherwise only heard while someone else spoke louder
        }
        return Diarization(turns, speakers_of(turns, embeddings))

    def _move(self, pipeline: Any, device: str) -> None:
        import torch

        pipeline.to(torch.device(device))
