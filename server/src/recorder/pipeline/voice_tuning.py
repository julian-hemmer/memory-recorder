"""Which `speakers.match_threshold` suits a set of voices: `recorder voices tune DIR`.

Recordings of known people are mixed into conversations, which go through pyannote like a real window. Each speaker it
finds is then compared with what the other conversations taught about everyone, as voices.py does.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import numpy as np

from ..config import SpeakersCfg
from .diarization import Diarizer, Turn
from .stt import SAMPLE_RATE, Audio

AUDIO_FILES = {".aac", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav", ".webm"}
PAUSE_S = (0.1, 1.0)  # between two clips
PEOPLE = (2, 4)  # in one conversation
MIN_CLIPS = 2


class TuningError(Exception):
    """The folder cannot be used. The message is for the user."""


@dataclass(frozen=True)
class Said:
    """Which person is really speaking between these seconds."""

    person: str
    start_s: float
    end_s: float


@dataclass(frozen=True)
class Sample:
    """A speaker found in a conversation."""

    conversation: int
    person: str
    speech_s: float
    embedding: list[float]


@dataclass(frozen=True)
class Comparison:
    """How much a sample resembles the person who speaks, and the closest of the others."""

    same: float
    other: float


@dataclass(frozen=True)
class Outcome:
    threshold: float
    recognised: float  # shares of the samples, from 0 to 1
    mistaken: float  # for someone else, when the person is known
    confused: float  # with someone else, when the person was never heard before


def find_clips(folder: Path) -> dict[str, list[Path]]:
    """One subfolder per person, with their recordings at any depth."""
    if not folder.is_dir():
        raise TuningError(f"{folder} is not a folder")
    clips = {
        person.name: sorted(path for path in person.rglob("*") if path.suffix.lower() in AUDIO_FILES)
        for person in sorted(folder.iterdir())
        if person.is_dir()
    }
    clips = {person: paths for person, paths in clips.items() if len(paths) >= MIN_CLIPS}
    if len(clips) < PEOPLE[0]:
        raise TuningError(f"{folder} needs one subfolder per person, at least 2, each with at least 2 recordings")
    return clips


def read_clip(path: Path | BinaryIO) -> Audio:
    """Any audio file, or an open one (standard input). Mono, 16 kHz."""
    import av  # comes with faster-whisper, in the `worker` extra

    name = path if isinstance(path, Path) else "the standard input"
    resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
    try:
        with av.open(str(path) if isinstance(path, Path) else path, mode="r") as container:
            frames = [piece for frame in container.decode(audio=0) for piece in resampler.resample(frame)]
            frames += resampler.resample(None)
    except (av.FFmpegError, IndexError) as error:  # IndexError: no audio in the file
        raise TuningError(f"cannot read {name}: {error}") from error
    if not frames:
        raise TuningError(f"cannot read {name}: no audio")
    return np.concatenate([frame.to_ndarray()[0] for frame in frames]).astype(np.float32)


def mix(
    clips: Mapping[str, Sequence[Path]],
    length_s: float,
    rng: random.Random,
    read: Callable[[Path], Audio] = read_clip,
) -> tuple[Audio, list[Said]]:
    """A conversation between a few people, one after the other. Nobody speaks as much as the others."""
    people = rng.sample(sorted(clips), min(rng.randint(*PEOPLE), len(clips)))
    weights = [rng.choice([1, 2, 4]) for _ in people]
    decks = {person: rng.sample(clips[person], len(clips[person])) for person in people}
    pieces: list[Audio] = []
    truth: list[Said] = []
    position = 0
    while position < length_s * SAMPLE_RATE:
        person = rng.choices(people, weights)[0]
        clip = decks[person].pop()
        decks[person].insert(0, clip)  # again later, if the conversation is longer than the recordings
        audio = read(clip)
        pause = np.zeros(round(rng.uniform(*PAUSE_S) * SAMPLE_RATE), dtype=np.float32)
        truth.append(Said(person, position / SAMPLE_RATE, (position + len(audio)) / SAMPLE_RATE))
        pieces += [audio, pause]
        position += len(audio) + len(pause)
    return np.concatenate(pieces), truth


def who(slot: int, turns: Sequence[Turn], truth: Sequence[Said]) -> str | None:
    """The person pyannote heard the most under this number."""
    heard: dict[str, float] = {}
    for turn in turns:
        for said in truth:
            overlap = min(turn.end_s, said.end_s) - max(turn.start_s, said.start_s)
            if turn.slot == slot and overlap > 0:
                heard[said.person] = heard.get(said.person, 0) + overlap
    return max(heard, key=lambda person: heard[person]) if heard else None


def collect(
    clips: Mapping[str, Sequence[Path]],
    diarizer: Diarizer,
    conversations: int,
    length_s: float,
    rng: random.Random,
    read: Callable[[Path], Audio] = read_clip,
) -> Iterator[list[Sample]]:
    """The samples of each conversation, as soon as it is analysed."""
    for number in range(conversations):
        audio, truth = mix(clips, length_s, rng, read)
        diarization = diarizer.diarize(audio)
        people = [(speaker, who(speaker.slot, diarization.turns, truth)) for speaker in diarization.speakers]
        yield [Sample(number, person, speaker.speech_s, speaker.embedding) for speaker, person in people if person]


def compare(samples: Sequence[Sample], cfg: SpeakersCfg) -> list[Comparison]:
    """Only samples of people heard in at least two conversations, with enough speech to be learned from."""
    samples = [sample for sample in samples if sample.speech_s >= cfg.min_speech_s]
    if not samples:
        return []
    vectors = np.array([sample.embedding for sample in samples], dtype=np.float64)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    similarities = vectors @ vectors.T
    comparisons = []
    for index, sample in enumerate(samples):
        known: dict[str, list[float]] = {}
        for other_index, other in enumerate(samples):
            if other.conversation != sample.conversation:
                known.setdefault(other.person, []).append(similarities[index, other_index])
        averages = {person: float(np.mean(values[-cfg.max_embeddings_per_voice :])) for person, values in known.items()}
        same = averages.pop(sample.person, None)
        if same is not None and averages:
            comparisons.append(Comparison(same, max(averages.values())))
    return comparisons


def outcome(comparisons: Sequence[Comparison], threshold: float) -> Outcome:
    def share(test: Callable[[Comparison], bool]) -> float:
        return sum(test(comparison) for comparison in comparisons) / len(comparisons)

    return Outcome(
        threshold,
        recognised=share(lambda item: item.same >= threshold and item.same >= item.other),
        mistaken=share(lambda item: item.other >= threshold and item.other > item.same),
        confused=share(lambda item: item.other >= threshold),
    )
