"""Window assembly: group spooled chunks into windows and map window time back to wall-clock time.

Chunks are concatenated without inserting silence; the OffsetMap keeps each piece's real start time,
so gaps (device VAD in phase 4, lost chunks) do not shift timestamps.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field

from recorder.audio.spool import ChunkMeta


@dataclass
class WindowPlan:
    chunks: list[ChunkMeta]
    reason: str  # length | gap | final | idle

    @property
    def recording_id(self) -> int:
        return self.chunks[0].recording_id

    @property
    def audio_s(self) -> float:
        return sum(c.n_samples for c in self.chunks) / self.chunks[0].sample_rate

    @property
    def start_ms(self) -> int:
        return self.chunks[0].start_ms

    @property
    def end_ms(self) -> int:
        return max(c.end_ms for c in self.chunks)

    @property
    def is_final(self) -> bool:
        return any(c.final for c in self.chunks)


def plan_windows(
    metas: list[ChunkMeta], now_ms: int, length_s: float, max_gap_s: float, idle_flush_s: float
) -> list[WindowPlan]:
    """Split one stream's chunks (sorted by seq) into closed windows. Open (incomplete) chunks are left out."""
    windows: list[WindowPlan] = []
    current: list[ChunkMeta] = []
    duration_s = 0.0
    prev_end_ms = 0

    def close(reason: str) -> None:
        nonlocal current, duration_s
        if current:
            windows.append(WindowPlan(current, reason))
        current, duration_s = [], 0.0

    for meta in metas:
        if current and (
            meta.start_ms - prev_end_ms > max_gap_s * 1000 or meta.recording_id != current[0].recording_id
        ):
            close("gap")
        current.append(meta)
        duration_s += meta.n_samples / meta.sample_rate
        prev_end_ms = meta.end_ms
        if meta.final:
            close("final")
        elif duration_s >= length_s:
            close("length")
    if current and now_ms - max(c.received_ms for c in current) > idle_flush_s * 1000:
        close("idle")
    return windows


@dataclass
class OffsetMap:
    """Concatenated-sample offset -> wall-clock ms."""

    sample_rate: int
    offsets: list[int] = field(default_factory=list)  # first sample of each piece in the concatenation
    starts_ms: list[int] = field(default_factory=list)  # wall-clock start of each piece

    @classmethod
    def from_chunks(cls, chunks: list[ChunkMeta]) -> OffsetMap:
        omap = cls(sample_rate=chunks[0].sample_rate)
        offset = 0
        for chunk in chunks:
            if chunk.n_samples == 0:
                continue
            omap.offsets.append(offset)
            omap.starts_ms.append(chunk.start_ms)
            offset += chunk.n_samples
        return omap

    def wallclock_ms(self, t_s: float) -> int:
        if not self.offsets:
            raise ValueError("empty offset map")
        sample = max(0.0, t_s * self.sample_rate)
        i = max(0, bisect.bisect_right(self.offsets, sample) - 1)
        return self.starts_ms[i] + round((sample - self.offsets[i]) * 1000 / self.sample_rate)
