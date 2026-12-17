from __future__ import annotations

import random
from pathlib import Path

import numpy as np
import pytest

from recorder.config import SpeakersCfg
from recorder.pipeline.diarization import Diarization, Turn, speakers_of
from recorder.pipeline.stt import SAMPLE_RATE, Audio
from recorder.pipeline.voice_tuning import (
    Comparison,
    Said,
    Sample,
    TuningError,
    collect,
    compare,
    find_clips,
    mix,
    outcome,
    who,
)

CFG = SpeakersCfg(min_speech_s=5)
CLIPS = {"1": [Path("1/a"), Path("1/b")], "2": [Path("2/a"), Path("2/b")], "3": [Path("3/a"), Path("3/b")]}


def read(path: Path) -> Audio:
    """Two seconds at a level that tells who speaks."""
    return np.full(2 * SAMPLE_RATE, float(path.parent.name), dtype=np.float32)


class PerfectDiarizer:
    model = "fake"

    def diarize(self, audio: Audio) -> Diarization:
        turns = []
        for slot, level in enumerate(sorted(set(audio.tolist()) - {0.0})):
            edges = np.flatnonzero(np.diff(np.concatenate([[0], audio == level, [0]]).astype(int))) / SAMPLE_RATE
            turns += [Turn(start, end, slot) for start, end in zip(edges[::2], edges[1::2], strict=True)]
        levels = sorted(set(audio.tolist()) - {0.0})
        return Diarization(turns, speakers_of(turns, {slot: np.eye(4)[int(x)] for slot, x in enumerate(levels)}))


def test_a_conversation_and_who_really_speaks() -> None:
    audio, truth = mix(CLIPS, 60, random.Random(1), read)
    assert len(audio) >= 60 * SAMPLE_RATE
    assert 2 <= len({said.person for said in truth}) <= 3
    for said in truth:
        middle = round((said.start_s + said.end_s) / 2 * SAMPLE_RATE)
        assert audio[middle] == float(said.person)


def test_perfect_voices_are_always_recognised() -> None:
    samples = [sample for found in collect(CLIPS, PerfectDiarizer(), 6, 60, random.Random(0), read) for sample in found]
    assert {sample.person for sample in samples} == set(CLIPS)
    result = outcome(compare(samples, CFG), 0.7)
    assert (result.recognised, result.mistaken, result.confused) == (1, 0, 0)


def test_a_speaker_is_the_person_heard_the_most() -> None:
    truth = [Said("anna", 0, 4), Said("bob", 5, 10)]
    assert who(0, [Turn(3, 8, slot=0), Turn(8, 10, slot=1)], truth) == "bob"
    assert who(2, [Turn(3, 8, slot=0)], truth) is None


def test_samples_are_compared_with_the_other_conversations() -> None:
    samples = [
        Sample(0, "anna", 60, [1, 0]),
        Sample(0, "bob", 60, [0, 2]),
        Sample(1, "anna", 60, [3, 4]),
        Sample(1, "bob", 2, [1, 0]),  # too short
    ]
    [anna] = compare(samples, CFG)
    assert anna.same == pytest.approx(0.6)
    assert anna.other == pytest.approx(0.8)
    assert compare([], CFG) == []


def test_outcome_at_a_threshold() -> None:
    comparisons = [Comparison(0.9, 0.2), Comparison(0.6, 0.65), Comparison(0.3, 0.1), Comparison(0.8, 0.6)]
    low, high = outcome(comparisons, 0.5), outcome(comparisons, 0.7)
    assert (low.recognised, low.mistaken, low.confused) == (0.5, 0.25, 0.5)
    assert (high.recognised, high.mistaken, high.confused) == (0.5, 0, 0)


def test_the_folder_has_one_subfolder_per_person(tmp_path: Path) -> None:
    for name in ("anna/1.wav", "anna/deeper/2.M4A", "bob/1.wav", "bob/notes.txt", "notes.txt"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    with pytest.raises(TuningError, match="at least 2"):  # bob has a single recording
        find_clips(tmp_path)
    (tmp_path / "bob/2.wav").touch()
    assert {person: len(paths) for person, paths in find_clips(tmp_path).items()} == {"anna": 2, "bob": 2}
    with pytest.raises(TuningError, match="not a folder"):
        find_clips(tmp_path / "missing")
