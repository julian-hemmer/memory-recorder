from recorder.config import SegmenterCfg
from recorder.pipeline.stt import Sentence
from recorder.pipeline.segmenter import group_sentences

CFG = SegmenterCfg(split_gap_s=20, max_s=180, min_s=15, merge_gap_s=60)


def s(a, b):
    return Sentence(a, b, "x")


def test_split_on_silence_and_length():
    sentences = [s(0, 5), s(6, 10), s(40, 50), s(51, 60)]
    # 0-10 (10 s) is shorter than min_s and is merged into the next group (gap 30 s <= merge_gap_s)
    assert group_sentences(sentences, CFG) == [[0, 1, 2, 3]]
    long = [s(i * 10, i * 10 + 9) for i in range(30)]  # 300 s of continuous speech
    groups = group_sentences(long, CFG)
    assert all(long[g[-1]].end_s - long[g[0]].start_s <= 180 for g in groups)
    assert sum(len(g) for g in groups) == 30


def test_isolated_short_segment_stays_alone():
    sentences = [s(0, 30), s(31, 60), s(200, 205), s(400, 450)]
    assert group_sentences(sentences, CFG) == [[0, 1], [2], [3]]


def test_empty():
    assert group_sentences([], CFG) == []
