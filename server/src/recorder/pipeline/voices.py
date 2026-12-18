"""Who speaks, from one window to the next: each speaker of a window is compared with the voices heard before.

A speaker who resembles nobody becomes a new voice without a name ("Unknown #N", N being its id). Later windows are
compared with it like with any other, which is how the same stranger is recognised again.

The owner's voice is "me". Its enrollment embeddings (enrollment.py) have no utterance, and are never forgotten.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

import numpy as np
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from ..config import SpeakersCfg
from ..db.models import NameEvidence, Utterance, Voice, VoiceEmbedding
from .diarization import Speaker

log = logging.getLogger(__name__)

VOICES_LOCK = 23_001  # advisory lock: otherwise two workers could each create a voice for the same stranger


class VoiceError(Exception):
    """The voices asked for cannot be used. The message is for the user."""


@dataclass(frozen=True)
class Match:
    voice_id: int
    similarity: float  # cosine, 1 is identical


def label(voice: Voice) -> str:
    if voice.is_owner:
        return f"me ({voice.name})" if voice.name else "me"
    return voice.name or f"Unknown #{voice.id}"


def lock(session: Session) -> None:
    """Until the end of the transaction."""
    session.execute(select(func.pg_advisory_xact_lock(VOICES_LOCK)))


def closest_voice(session: Session, embedding: Sequence[float], model: str) -> Match | None:
    """Compared with the average of what is known of each voice: one odd embedding must not attract strangers."""
    similarity = func.avg(1 - VoiceEmbedding.embedding.cosine_distance(embedding))
    row = session.execute(
        select(VoiceEmbedding.voice_id, similarity.label("similarity"))
        .where(VoiceEmbedding.model == model)  # vectors of different models cannot be compared
        .group_by(VoiceEmbedding.voice_id)
        .order_by(similarity.desc(), VoiceEmbedding.voice_id)
        .limit(1)
    ).one_or_none()
    return Match(row.voice_id, row.similarity) if row else None


def forget_oldest(session: Session, voice_id: int, model: str, cfg: SpeakersCfg) -> None:
    """Keep the latest embeddings of a voice, which follow how the person sounds now, and the owner's enrollment."""
    learned = [VoiceEmbedding.voice_id == voice_id, VoiceEmbedding.model == model]
    if session.scalar(select(Voice.is_owner).where(Voice.id == voice_id)):
        learned.append(VoiceEmbedding.utterance_id.is_not(None))
    kept = (
        select(VoiceEmbedding.id)
        .where(*learned)
        .order_by(VoiceEmbedding.created_at.desc(), VoiceEmbedding.id.desc())
        .limit(cfg.max_embeddings_per_voice)
    )
    session.execute(delete(VoiceEmbedding).where(*learned, VoiceEmbedding.id.not_in(kept)))


def recognise(
    session: Session, utterances: Sequence[Utterance], speakers: Sequence[Speaker], model: str, cfg: SpeakersCfg
) -> None:
    """Give the utterances of one window their `voice_id`, and learn from them. They must already have an id."""
    lock(session)
    # The most heard first: their embedding is the most reliable.
    for speaker in sorted(speakers, key=lambda speaker: speaker.speech_s, reverse=True):
        said = [utterance for utterance in utterances if utterance.speaker_slot == speaker.slot]
        if not said:
            continue
        enough = speaker.speech_s >= cfg.min_speech_s
        match = closest_voice(session, speaker.embedding, model)
        if match is not None and match.similarity >= cfg.match_threshold:
            voice_id = match.voice_id
        elif enough:
            voice = Voice()
            session.add(voice)
            session.flush()
            voice_id = voice.id
        else:
            continue  # a few words are not enough to tell that this is someone new
        for utterance in said:
            utterance.voice_id = voice_id
        if enough:
            source = max(said, key=lambda utterance: utterance.ends_at - utterance.starts_at)
            session.add(
                VoiceEmbedding(voice_id=voice_id, utterance_id=source.id, model=model, embedding=speaker.embedding)
            )
            session.flush()
            forget_oldest(session, voice_id, model, cfg)


def merge(session: Session, kept_id: int, other_id: int, cfg: SpeakersCfg) -> Voice:
    """Two voices are the same person: everything goes to the first one, and the other disappears."""
    if kept_id == other_id:
        raise VoiceError("a voice cannot be merged with itself")
    lock(session)
    voices = {
        voice.id: voice
        for voice in session.scalars(
            select(Voice).where(Voice.id.in_([kept_id, other_id])).order_by(Voice.id).with_for_update()
        )
    }
    for voice_id in (kept_id, other_id):
        if voice_id not in voices:
            raise VoiceError(f"there is no voice #{voice_id}")
    kept, other = voices[kept_id], voices[other_id]
    name, is_owner = kept.name or other.name, kept.is_owner or other.is_owner
    consent_given_at = kept.consent_given_at or other.consent_given_at
    rejected_names = sorted(set(kept.rejected_names) | set(other.rejected_names))
    for table in (Utterance, VoiceEmbedding, NameEvidence):
        session.execute(update(table).where(table.voice_id == other_id).values(voice_id=kept_id))
    # Before the owner changes: there can only be one. Not session.delete(): the ORM may remember the old embeddings.
    session.execute(delete(Voice).where(Voice.id == other_id))
    kept.name, kept.is_owner, kept.consent_given_at = name, is_owner, consent_given_at
    kept.rejected_names = rejected_names
    session.flush()
    for model in session.scalars(select(VoiceEmbedding.model).where(VoiceEmbedding.voice_id == kept_id).distinct()):
        forget_oldest(session, kept_id, model, cfg)
    return kept


def name(session: Session, voice_id: int, new_name: str | None) -> Voice:
    """None removes the name."""
    new_name = new_name.strip() if new_name is not None else None
    if new_name == "":
        raise VoiceError("a name cannot be blank")
    voice = session.get(Voice, voice_id, with_for_update=True)
    if voice is None:
        raise VoiceError(f"there is no voice #{voice_id}")
    voice.name = new_name
    session.flush()
    return voice


@dataclass(frozen=True)
class Enrolled:
    owner: Voice
    absorbed: int | None  # the voice that was already the owner's, under another id
    absorbed_label: str | None


def forget_enrollment(session: Session, voice_id: int, model: str) -> None:
    session.execute(
        delete(VoiceEmbedding).where(
            VoiceEmbedding.voice_id == voice_id, VoiceEmbedding.model == model, VoiceEmbedding.utterance_id.is_(None)
        )
    )


def enroll(session: Session, embeddings: Sequence[Sequence[float]], model: str, cfg: SpeakersCfg) -> Enrolled:
    """Make these embeddings the owner's voice. A voice heard before that sounds the same is the owner's too."""
    lock(session)
    owner = session.scalars(select(Voice).where(Voice.is_owner).with_for_update()).one_or_none()
    normalised = [np.array(item) / np.linalg.norm(item) for item in embeddings]
    match = closest_voice(session, np.mean(normalised, axis=0).tolist(), model)
    absorbed = absorbed_label = None
    if owner is not None:  # a new enrollment replaces the previous one
        forget_enrollment(session, owner.id, model)
    if match is not None and match.similarity >= cfg.match_threshold and (owner is None or match.voice_id != owner.id):
        found = session.get_one(Voice, match.voice_id)
        absorbed, absorbed_label = found.id, label(found)
        if owner is None:
            found.is_owner, owner, absorbed = True, found, None
        else:
            merge(session, owner.id, found.id, cfg)
    if owner is None:
        owner = Voice(is_owner=True)
        session.add(owner)
    session.flush()
    session.add_all(VoiceEmbedding(voice_id=owner.id, model=model, embedding=list(item)) for item in embeddings)
    session.flush()
    return Enrolled(owner, absorbed, absorbed_label)


def forget(session: Session, voice_id: int) -> None:
    """Delete a voice and its embeddings and name evidence. What it said stays, without a speaker."""
    lock(session)
    if session.execute(delete(Voice).where(Voice.id == voice_id).returning(Voice.id)).scalar_one_or_none() is None:
        raise VoiceError(f"there is no voice #{voice_id}")


def set_consent(session: Session, voice_id: int, given_at: datetime | None) -> Voice:
    voice = session.get(Voice, voice_id, with_for_update=True)
    if voice is None:
        raise VoiceError(f"there is no voice #{voice_id}")
    voice.consent_given_at = given_at
    session.flush()
    return voice
