"""Transcription windows: which chunks go together, and what time it was at a given point of their audio.

Chunks are put end to end without filling the gaps with silence; `OffsetMap` gives each instant its real time back.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from ..config import WindowCfg
from ..db.models import Chunk


def chunk_end(chunk: Chunk) -> datetime:
    return chunk.starts_at + timedelta(seconds=chunk.n_samples / chunk.sample_rate)


def plan_windows(chunks: Sequence[Chunk], now: datetime, cfg: WindowCfg) -> list[list[Chunk]]:
    """Split one recording's waiting chunks (sorted by seq) into complete windows; the rest keeps waiting.

    A window never skips a seq, so a chunk that arrives late is never mistaken for one already transcribed.
    """
    windows: list[list[Chunk]] = []
    current: list[Chunk] = []
    duration_s = 0.0
    for chunk in chunks:
        if current:
            previous = current[-1]
            jump_s = (chunk.starts_at - chunk_end(previous)).total_seconds()
            if chunk.seq != previous.seq + 1 or abs(jump_s) > cfg.max_gap_s:
                windows.append(current)
                current, duration_s = [], 0.0
        current.append(chunk)
        duration_s += chunk.n_samples / chunk.sample_rate
        if duration_s >= cfg.length_s:
            windows.append(current)
            current, duration_s = [], 0.0
    if current and now - max(chunk.created_at for chunk in current) >= timedelta(seconds=cfg.idle_flush_s):
        windows.append(current)
    return windows


class OffsetMap:
    """Seconds into the concatenated audio -> wall-clock time."""

    def __init__(self, sample_rate: int) -> None:
        self.sample_rate = sample_rate
        self.offsets: list[int] = []  # first sample of each piece in the concatenation
        self.starts: list[datetime] = []
        self.n_samples = 0

    def append(self, starts_at: datetime, n_samples: int) -> None:
        self.offsets.append(self.n_samples)
        self.starts.append(starts_at)
        self.n_samples += n_samples

    def start(self, seconds: float) -> datetime:
        """When speech starting there started. On a boundary, that is the beginning of the next piece."""
        return self._at(seconds, bisect_right(self.offsets, self._sample(seconds)) - 1)

    def end(self, seconds: float) -> datetime:
        """When speech ending there ended. On a boundary, that is the end of the previous piece, before the gap."""
        return self._at(seconds, max(0, bisect_left(self.offsets, self._sample(seconds)) - 1))

    def _sample(self, seconds: float) -> int:
        return min(max(0, round(seconds * self.sample_rate)), self.n_samples)

    def _at(self, seconds: float, piece: int) -> datetime:
        inside = self._sample(seconds) - self.offsets[piece]
        return self.starts[piece] + timedelta(seconds=inside / self.sample_rate)

    def to_json(self) -> list[Any]:
        return [
            {"sample": offset, "starts_at": start.isoformat()}
            for offset, start in zip(self.offsets, self.starts, strict=True)
        ]
