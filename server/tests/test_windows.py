from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from recorder.audio.windows import OffsetMap, plan_windows
from recorder.config import WindowCfg
from recorder.db.models import Chunk

T0 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
RATE = 16_000
CFG = WindowCfg(length_s=60, max_gap_s=30, idle_flush_s=120)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def chunk(seq: int, start: float | None = None, seconds: float = 10) -> Chunk:
    start = seq * 10 if start is None else start
    return Chunk(
        seq=seq, starts_at=at(start), created_at=at(start + seconds), sample_rate=RATE, n_samples=int(seconds * RATE)
    )


def plan(chunks: list[Chunk], now: float) -> list[list[int]]:
    return [[chunk.seq for chunk in window] for window in plan_windows(chunks, at(now), CFG)]


def test_a_full_window_is_closed_and_the_rest_waits() -> None:
    assert plan([chunk(seq) for seq in range(8)], now=80) == [[0, 1, 2, 3, 4, 5]]


def test_nothing_waits_longer_than_the_idle_delay() -> None:
    assert plan([chunk(0), chunk(1)], now=139) == []
    assert plan([chunk(0), chunk(1)], now=140) == [[0, 1]]
    assert plan([], now=1000) == []


def test_a_jump_in_time_closes_the_window() -> None:
    assert plan([chunk(0), chunk(1, start=41)], now=60) == [[0]]
    assert plan([chunk(0), chunk(1, start=39)], now=60) == []
    assert plan([chunk(0, start=500), chunk(1, start=0)], now=60) == [[0]]


def test_a_missing_seq_closes_the_window() -> None:
    """Otherwise the missing chunk, arriving later, would fall inside a window that is already transcribed."""
    assert plan([chunk(0), chunk(2)], now=40) == [[0]]


@pytest.fixture
def gap_map() -> OffsetMap:
    """10 s of audio, 15 s of nothing, then 10 s of audio."""
    times = OffsetMap(RATE)
    times.append(at(0), 10 * RATE)
    times.append(at(25), 10 * RATE)
    return times


def test_offset_map_gives_real_times_back(gap_map: OffsetMap) -> None:
    assert gap_map.start(0) == at(0)
    assert gap_map.start(9.5) == at(9.5)
    assert gap_map.start(12) == gap_map.end(12) == at(27)


def test_speech_at_the_edge_of_a_gap_does_not_include_the_gap(gap_map: OffsetMap) -> None:
    assert gap_map.end(10) == at(10)
    assert gap_map.start(10) == at(25)


def test_times_outside_the_audio_are_clamped(gap_map: OffsetMap) -> None:
    assert gap_map.start(-1) == gap_map.end(-1) == at(0)
    assert gap_map.end(20.4) == at(35)
