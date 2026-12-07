from recorder.audio.spool import ChunkMeta
from recorder.audio.windows import OffsetMap, plan_windows

SR = 16000


def chunk(seq, start_ms, seconds=60, received_ms=None, final=False, rec=1):
    return ChunkMeta("pin-01", "b1", seq, rec, "pcm_s16le", SR, int(seconds * SR), int(seconds * SR) * 2, start_ms,
                     received_ms if received_ms is not None else start_ms + int(seconds * 1000), final)


def plan(metas, now_ms):
    return plan_windows(metas, now_ms, length_s=300, max_gap_s=30, idle_flush_s=120)


def test_length_closes_window_and_leaves_rest_open():
    metas = [chunk(i, i * 60_000) for i in range(7)]
    windows = plan(metas, now_ms=7 * 60_000)
    assert [len(w.chunks) for w in windows] == [5]
    assert windows[0].reason == "length"


def test_gap_closes_window():
    metas = [chunk(0, 0), chunk(1, 60_000), chunk(2, 10 * 60_000)]
    windows = plan(metas, now_ms=11 * 60_000)
    assert [(len(w.chunks), w.reason) for w in windows] == [(2, "gap")]


def test_final_and_idle():
    assert plan([chunk(0, 0), chunk(1, 60_000, final=True)], now_ms=0)[0].reason == "final"
    metas = [chunk(0, 0, received_ms=1000)]
    assert plan(metas, now_ms=1000 + 60_000) == []
    assert plan(metas, now_ms=1000 + 121_000)[0].reason == "idle"


def test_offset_map_keeps_real_times_across_gaps():
    metas = [chunk(0, 1_000_000, seconds=10), chunk(1, 1_025_000, seconds=10)]  # 15 s gap between them
    omap = OffsetMap.from_chunks(metas)
    assert omap.wallclock_ms(0) == 1_000_000
    assert omap.wallclock_ms(9.5) == 1_009_500
    assert omap.wallclock_ms(10.0) == 1_025_000  # start of the second piece
    assert omap.wallclock_ms(12.0) == 1_027_000
