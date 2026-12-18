"""The owner's voice, known from the start: `recorder enroll FILE`, with a minute or two of the owner reading aloud.

The recording is cut into pieces that pyannote analyses like a window, so that their embeddings can be compared with
the ones of real conversations. Only the embeddings are kept: the audio never leaves memory.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations

import numpy as np

from ..config import SpeakersCfg
from .diarization import Diarizer
from .stt import SAMPLE_RATE, Audio

PIECE_S = 30
MIN_SPEECH_S = 30  # in all; more is better, up to a few minutes


class EnrollmentError(Exception):
    """The recording cannot be used. The message is for the user."""


@dataclass(frozen=True)
class Enrollment:
    embeddings: list[list[float]]
    speech_s: float


def pieces(audio: Audio) -> list[Audio]:
    """PIECE_S each; a short end goes with the piece before it."""
    size = PIECE_S * SAMPLE_RATE
    cuts = list(range(size, len(audio), size))
    if cuts and len(audio) - cuts[-1] < size // 2:
        cuts.pop()
    return np.split(audio, cuts)


def cosine(a: list[float], b: list[float]) -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))


def owner_embeddings(audio: Audio, diarizer: Diarizer, cfg: SpeakersCfg) -> Enrollment:
    """One embedding per piece, of whoever speaks the most in it. Refuses a recording with someone else in it."""
    embeddings: list[list[float]] = []
    speech_s = 0.0
    for piece in pieces(audio):
        speakers = sorted(diarizer.diarize(piece).speakers, key=lambda speaker: speaker.speech_s, reverse=True)
        if not speakers or speakers[0].speech_s < cfg.min_speech_s:
            continue
        main, *others = speakers
        for other in others:
            # pyannote sometimes hears one person as two: that is only someone else if the voices differ
            if other.speech_s >= cfg.min_speech_s and cosine(other.embedding, main.embedding) < cfg.match_threshold:
                raise EnrollmentError("someone else speaks in this recording: record yourself alone")
        embeddings.append(main.embedding)
        speech_s += main.speech_s
    if speech_s < MIN_SPEECH_S:
        raise EnrollmentError(
            f"only {speech_s:.0f} s of speech could be used, {MIN_SPEECH_S} s at least: read aloud for 1 to 2 minutes"
        )
    if any(cosine(a, b) < cfg.match_threshold for a, b in combinations(embeddings, 2)):
        raise EnrollmentError("this recording sounds like several people: record yourself alone")
    return Enrollment(embeddings, speech_s)
