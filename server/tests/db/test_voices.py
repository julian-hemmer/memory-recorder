from __future__ import annotations

import math

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from recorder.config import SpeakersCfg
from recorder.db.models import NameEvidence, Utterance, Voice, VoiceEmbedding, Window
from recorder.pipeline.diarization import Speaker
from recorder.pipeline.voices import VoiceError, closest_voice, forget_oldest, label, merge, recognise

from .factories import (
    at,
    count_rows,
    make_device,
    make_recording,
    make_segment,
    make_utterance,
    make_voice,
    make_window,
)

MODEL = "speaker"
CFG = SpeakersCfg(match_threshold=0.7, min_speech_s=5, max_embeddings_per_voice=3)


def towards(degrees: float) -> list[float]:
    """The similarity of two of these is the cosine of the angle in between."""
    return [math.cos(math.radians(degrees)), math.sin(math.radians(degrees))]


@pytest.fixture
def window(session: Session) -> Window:
    return make_window(session, make_recording(session, make_device(session)))


def hear(session: Session, window: Window, *speakers: Speaker) -> list[int | None]:
    """One sentence per speaker. Returns whose voice each one is."""
    utterances = []
    for speaker in speakers:
        utterance = make_utterance(session, window)
        utterance.speaker_slot = speaker.slot
        utterances.append(utterance)
    recognise(session, utterances, speakers, MODEL, CFG)
    session.flush()
    return [utterance.voice_id for utterance in utterances]


def teach(session: Session, voice: Voice, *degrees: float, model: str = MODEL) -> None:
    for angle in degrees:
        session.add(VoiceEmbedding(voice_id=voice.id, model=model, embedding=towards(angle)))
        session.flush()


def test_strangers_become_voices_without_a_name(session: Session, window: Window) -> None:
    first, second = hear(session, window, Speaker(0, 60, towards(0)), Speaker(1, 60, towards(90)))
    assert first != second
    voice = session.get_one(Voice, first)
    assert (voice.name, label(voice)) == (None, f"Unknown #{first}")
    assert hear(session, window, Speaker(0, 60, towards(80)), Speaker(1, 60, towards(10))) == [second, first]
    assert count_rows(session, "voices") == 2
    assert count_rows(session, "voice_embeddings") == 4


def test_the_threshold_separates_a_known_voice_from_a_new_one(session: Session, window: Window) -> None:
    marc = make_voice(session, "Marc")
    teach(session, marc, 0)
    assert hear(session, window, Speaker(0, 60, towards(44))) == [marc.id]  # cos 44° = 0.72
    assert hear(session, window, Speaker(0, 60, towards(-60))) != [marc.id]


def test_the_closest_voice_wins_on_average(session: Session) -> None:
    marc, julie = make_voice(session, "Marc"), make_voice(session, "Julie")
    teach(session, marc, 0, 80)
    teach(session, julie, 30, 35)
    match = closest_voice(session, towards(5), MODEL)
    assert match is not None
    assert match.voice_id == julie.id
    assert match.similarity == pytest.approx((math.cos(math.radians(25)) + math.cos(math.radians(30))) / 2)


def test_embeddings_of_another_model_are_not_compared(session: Session) -> None:
    session.add(VoiceEmbedding(voice_id=make_voice(session).id, model="old", embedding=[1.0, 0.0, 0.0]))
    session.flush()
    assert closest_voice(session, towards(0), MODEL) is None


def test_a_few_words_are_recognised_but_not_learned(session: Session, window: Window) -> None:
    marc = make_voice(session, "Marc")
    teach(session, marc, 0)
    assert hear(session, window, Speaker(0, 2, towards(10)), Speaker(1, 2, towards(90))) == [marc.id, None]
    assert count_rows(session, "voices") == 1
    assert count_rows(session, "voice_embeddings") == 1


def test_a_speaker_without_a_sentence_is_ignored(session: Session) -> None:
    recognise(session, [], [Speaker(0, 60, towards(0))], MODEL, CFG)
    assert count_rows(session, "voices") == 0


def test_the_embedding_points_at_the_longest_sentence(session: Session, window: Window) -> None:
    short, long = make_utterance(session, window), make_utterance(session, window, start=10)
    short.speaker_slot = long.speaker_slot = 0
    long.ends_at = at(60)
    recognise(session, [short, long], [Speaker(0, 60, towards(0))], MODEL, CFG)
    assert session.scalars(select(VoiceEmbedding.utterance_id)).one() == long.id
    assert short.voice_id == long.voice_id is not None


def test_only_the_latest_embeddings_are_kept(session: Session, window: Window) -> None:
    marc, julie = make_voice(session, "Marc"), make_voice(session, "Julie")
    teach(session, julie, 90)
    teach(session, marc, 1, 2, 3)
    teach(session, marc, 0, model="old")
    hear(session, window, Speaker(0, 60, towards(4)))
    kept = session.scalars(
        select(VoiceEmbedding).where(VoiceEmbedding.voice_id == marc.id).order_by(VoiceEmbedding.id)
    ).all()
    angles = [(item.model, round(math.degrees(math.atan2(item.embedding[1], item.embedding[0])))) for item in kept]
    assert angles == [(MODEL, 2), (MODEL, 3), ("old", 0), (MODEL, 4)]
    forget_oldest(session, marc.id, MODEL, CFG)
    assert session.scalar(select(func.count()).where(VoiceEmbedding.voice_id == julie.id)) == 1


def test_merge_moves_everything_to_the_voice_that_is_kept(session: Session, window: Window) -> None:
    unknown, julie = make_voice(session), make_voice(session, "Julie", is_owner=True)
    julie.consent_given_at = at(0)
    teach(session, unknown, 0, 1)
    teach(session, julie, 2, 3)
    segment = make_segment(session, window.recording)
    said = make_utterance(session, window, segment, julie)
    session.add(NameEvidence(voice_id=julie.id, segment_id=segment.id, name="Julie", cue="addressed"))
    session.flush()
    session.refresh(julie, ["embeddings"])

    kept = merge(session, unknown.id, julie.id, CFG)
    session.commit()

    assert (kept.id, kept.name, kept.is_owner, kept.consent_given_at) == (unknown.id, "Julie", True, at(0))
    assert session.scalars(select(Voice.id)).all() == [kept.id]
    assert session.scalar(select(Utterance.voice_id).where(Utterance.id == said.id)) == kept.id
    assert session.scalars(select(NameEvidence.voice_id)).all() == [kept.id]
    assert set(session.scalars(select(VoiceEmbedding.voice_id))) == {kept.id}
    assert count_rows(session, "voice_embeddings") == CFG.max_embeddings_per_voice


def test_merge_keeps_the_name_of_the_first_voice(session: Session) -> None:
    marc, marco = make_voice(session, "Marc"), make_voice(session, "Marco")
    assert merge(session, marc.id, marco.id, CFG).name == "Marc"


def test_voices_that_cannot_be_merged(session: Session) -> None:
    marc = make_voice(session, "Marc")
    with pytest.raises(VoiceError, match="itself"):
        merge(session, marc.id, marc.id, CFG)
    with pytest.raises(VoiceError, match="no voice #999"):
        merge(session, marc.id, 999, CFG)
    with pytest.raises(VoiceError, match="no voice #999"):
        merge(session, 999, marc.id, CFG)
