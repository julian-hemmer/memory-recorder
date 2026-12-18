from __future__ import annotations

import math

import numpy as np
import pytest

from recorder.config import SpeakersCfg
from recorder.pipeline.diarization import Diarization, Speaker
from recorder.pipeline.enrollment import PIECE_S, EnrollmentError, owner_embeddings, pieces
from recorder.pipeline.stt import SAMPLE_RATE, Audio

CFG = SpeakersCfg(match_threshold=0.65, min_speech_s=5)


def towards(degrees: float) -> list[float]:
    return [math.cos(math.radians(degrees)), math.sin(math.radians(degrees))]


class ScriptedDiarizer:
    """Gives the speakers of each piece in turn."""

    model = "fake"

    def __init__(self, *pieces: list[Speaker]) -> None:
        self.pieces = list(pieces)
        self.heard: list[int] = []

    def diarize(self, audio: Audio) -> Diarization:
        self.heard.append(len(audio))
        return Diarization([], self.pieces.pop(0))


def seconds(length: float) -> Audio:
    return np.zeros(round(length * SAMPLE_RATE), dtype=np.float32)


def test_pieces_keep_a_short_end_with_the_one_before() -> None:
    assert [len(piece) / SAMPLE_RATE for piece in pieces(seconds(100))] == [30, 30, 40]
    assert [len(piece) / SAMPLE_RATE for piece in pieces(seconds(70))] == [30, 40]
    assert [len(piece) / SAMPLE_RATE for piece in pieces(seconds(20))] == [20]


def test_one_embedding_per_piece_of_the_main_speaker() -> None:
    diarizer = ScriptedDiarizer(
        [Speaker(0, 25, towards(0)), Speaker(1, 8, towards(10))],  # one person heard as two: fine
        [Speaker(0, 3, towards(5))],  # too short
        [Speaker(1, 2, towards(90)), Speaker(0, 28, towards(5))],
    )
    enrollment = owner_embeddings(seconds(3 * PIECE_S), diarizer, CFG)
    assert enrollment.embeddings == [towards(0), towards(5)]
    assert enrollment.speech_s == 53


def test_someone_else_in_a_piece_is_refused() -> None:
    diarizer = ScriptedDiarizer([Speaker(0, 20, towards(0)), Speaker(1, 10, towards(90))])
    with pytest.raises(EnrollmentError, match="someone else"):
        owner_embeddings(seconds(PIECE_S), diarizer, CFG)


def test_a_different_voice_in_another_piece_is_refused() -> None:
    diarizer = ScriptedDiarizer([Speaker(0, 25, towards(0))], [Speaker(0, 25, towards(90))])
    with pytest.raises(EnrollmentError, match="several people"):
        owner_embeddings(seconds(2 * PIECE_S), diarizer, CFG)


def test_too_little_speech_is_refused() -> None:
    with pytest.raises(EnrollmentError, match="only 20 s"):
        owner_embeddings(seconds(PIECE_S), ScriptedDiarizer([Speaker(0, 20, towards(0))]), CFG)
    with pytest.raises(EnrollmentError, match="only 0 s"):
        owner_embeddings(seconds(PIECE_S), ScriptedDiarizer([]), CFG)
