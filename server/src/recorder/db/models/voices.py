from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import (
    REAL,
    Boolean,
    CheckConstraint,
    Computed,
    ForeignKey,
    Index,
    Integer,
    Text,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..base import TIMESTAMPTZ, Base, CreatedAtMixin, identity_pk, in_list


class NameCue(StrEnum):
    ADDRESSED = "addressed"
    INTRODUCED = "introduced"
    SELF_INTRODUCED = "self_introduced"


class Voice(CreatedAtMixin, Base):
    __tablename__ = "voices"
    __table_args__ = (
        CheckConstraint("name IS NULL OR name ~ '\\S'", name="name_not_blank"),
        Index("uq_voices_single_owner", "is_owner", unique=True, postgresql_where=text("is_owner")),
    )

    id: Mapped[int] = identity_pk()
    name: Mapped[str | None] = mapped_column(Text)
    is_owner: Mapped[bool] = mapped_column(Boolean, server_default=false())
    consent_given_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    # Suggested names the user refused, case-folded: they are not suggested again
    rejected_names: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"))

    embeddings: Mapped[list[VoiceEmbedding]] = relationship(
        back_populates="voice", cascade="all, delete-orphan", passive_deletes=True
    )
    evidence: Mapped[list[NameEvidence]] = relationship(
        back_populates="voice", cascade="all, delete-orphan", passive_deletes=True
    )


class VoiceEmbedding(CreatedAtMixin, Base):
    __tablename__ = "voice_embeddings"
    __table_args__ = (
        CheckConstraint("model <> ''", name="model_not_blank"),
        Index("ix_voice_embeddings_voice_id_model", "voice_id", "model"),
        Index("ix_voice_embeddings_utterance_id", "utterance_id"),
    )

    id: Mapped[int] = identity_pk()
    voice_id: Mapped[int] = mapped_column(ForeignKey("voices.id", ondelete="CASCADE"))
    utterance_id: Mapped[int | None] = mapped_column(ForeignKey("utterances.id", ondelete="SET NULL"))
    model: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(VECTOR())
    dimensions: Mapped[int] = mapped_column(Integer, Computed("vector_dims(embedding)", persisted=True))

    voice: Mapped[Voice] = relationship(back_populates="embeddings")


class NameEvidence(CreatedAtMixin, Base):
    __tablename__ = "name_evidence"
    __table_args__ = (
        CheckConstraint(in_list("cue", NameCue), name="cue_known"),
        CheckConstraint("name ~ '\\S'", name="name_not_blank"),
        CheckConstraint("confidence IS NULL OR confidence BETWEEN 0 AND 1", name="confidence_range"),
        Index("ix_name_evidence_voice_id_name", "voice_id", "name"),
        Index("ix_name_evidence_segment_id", "segment_id"),
        Index("ix_name_evidence_utterance_id", "utterance_id"),
    )

    id: Mapped[int] = identity_pk()
    voice_id: Mapped[int] = mapped_column(ForeignKey("voices.id", ondelete="CASCADE"))
    segment_id: Mapped[int] = mapped_column(ForeignKey("segments.id", ondelete="CASCADE"))
    utterance_id: Mapped[int | None] = mapped_column(ForeignKey("utterances.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(Text)
    cue: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(REAL)

    voice: Mapped[Voice] = relationship(back_populates="evidence")
