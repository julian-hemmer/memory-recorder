"""Who speaks, from one window to the next: each speaker of a window is compared with the voices heard before.

A speaker who resembles nobody becomes a new voice without a name ("Unknown #N", N being its id). Later windows are
compared with it like with any other, which is how the same stranger is recognised again.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass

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
    """Keep the latest embeddings of a voice, which follow how the person sounds now."""
    kept = (
        select(VoiceEmbedding.id)
        .where(VoiceEmbedding.voice_id == voice_id, VoiceEmbedding.model == model)
        .order_by(VoiceEmbedding.created_at.desc(), VoiceEmbedding.id.desc())
        .limit(cfg.max_embeddings_per_voice)
    )
    session.execute(
        delete(VoiceEmbedding).where(
            VoiceEmbedding.voice_id == voice_id, VoiceEmbedding.model == model, VoiceEmbedding.id.not_in(kept)
        )
    )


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
    for table in (Utterance, VoiceEmbedding, NameEvidence):
        session.execute(update(table).where(table.voice_id == other_id).values(voice_id=kept_id))
    # Before the owner changes: there can only be one. Not session.delete(): the ORM may remember the old embeddings.
    session.execute(delete(Voice).where(Voice.id == other_id))
    kept.name, kept.is_owner, kept.consent_given_at = name, is_owner, consent_given_at
    session.flush()
    for model in session.scalars(select(VoiceEmbedding.model).where(VoiceEmbedding.voice_id == kept_id).distinct()):
        forget_oldest(session, kept_id, model, cfg)
    return kept
