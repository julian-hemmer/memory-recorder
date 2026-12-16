from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from recorder.config import ConversationCfg
from recorder.pipeline.conversations import Block, group

T0 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
CFG = ConversationCfg(gap_s=120, min_s=30, short_gap_s=300, max_s=1800)


def block(start: float, end: float) -> Block:
    return Block(T0 + timedelta(seconds=start), T0 + timedelta(seconds=end))


def ranges(*times: tuple[float, float], cfg: ConversationCfg = CFG) -> list[tuple[float, float]]:
    return [
        ((item.starts_at - T0).total_seconds(), (item.ends_at - T0).total_seconds())
        for item in group([block(start, end) for start, end in times], cfg)
    ]


def test_nothing_said() -> None:
    assert ranges() == []


def test_a_silence_longer_than_the_gap_ends_a_conversation() -> None:
    assert ranges((0, 40), (160, 170)) == [(0, 170)]
    assert ranges((0, 40), (161, 170)) == [(0, 40), (161, 170)]


def test_a_short_conversation_waits_longer_for_the_rest() -> None:
    assert ranges((0, 5), (305, 400)) == [(0, 400)]
    assert ranges((0, 5), (306, 400)) == [(0, 5), (306, 400)]
    assert ranges((0, 30), (151, 400)) == [(0, 30), (151, 400)]  # min_s is enough


def test_a_short_conversation_never_waits_less_than_a_long_one() -> None:
    assert ranges((0, 5), (100, 110), cfg=ConversationCfg(gap_s=120, short_gap_s=60)) == [(0, 110)]


def test_a_conversation_never_exceeds_the_maximum() -> None:
    speech = [(start, start + 9.0) for start in range(0, 4000, 10)]
    assert ranges(*speech) == [(0, 1799), (1800, 3599), (3600, 3999)]


def test_overlapping_speech_stays_together() -> None:
    assert ranges((0, 1799), (1790, 1805)) == [(0, 1805)]
    assert ranges((0, 100), (10, 20), (150, 160)) == [(0, 160)]  # the silence is counted from 100, not from 20


def test_order_does_not_matter() -> None:
    assert ranges((400, 450), (0, 40), (50, 60)) == [(0, 60), (400, 450)]


@pytest.mark.parametrize("cut", range(1, 8))
def test_the_result_does_not_depend_on_where_a_window_ends(cut: int) -> None:
    speech = [(0, 40), (50, 60), (240, 243), (250, 300), (700, 705), (950, 960), (961, 1000), (1200, 1300)]
    before = ranges(*speech[:cut])
    assert ranges(*before, *speech[cut:]) == ranges(*speech)
