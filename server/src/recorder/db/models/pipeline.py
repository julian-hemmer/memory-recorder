from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..base import (
    FRENCH_TSVECTOR,
    TIMESTAMPTZ,
    Base,
    CreatedAtMixin,
    empty_json_array,
    identity_pk,
    in_list,
)

if TYPE_CHECKING:
    from .devices import Recording
    from .search import TextEmbedding
    from .voices import Voice


class Chunk(CreatedAtMixin, Base):
    """A chunk received by /ingest. The row outlives the audio in the spool, so late retries are still recognised."""

    __tablename__ = "chunks"
    __table_args__ = (
        CheckConstraint("seq >= 0", name="seq_non_negative"),
        CheckConstraint("sample_rate > 0", name="sample_rate_positive"),
        CheckConstraint("n_samples > 0", name="n_samples_positive"),
    )

    recording_id: Mapped[int] = mapped_column(ForeignKey("recordings.id", ondelete="CASCADE"), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    starts_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    codec: Mapped[str] = mapped_column(Text)
    sample_rate: Mapped[int] = mapped_column(Integer)
    n_samples: Mapped[int] = mapped_column(Integer)
    gap_before: Mapped[bool] = mapped_column(Boolean, server_default=false())

    recording: Mapped[Recording] = relationship(back_populates="chunks")


class WindowStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


WINDOW_QUEUE_STATUSES = (WindowStatus.PENDING, WindowStatus.PROCESSING)


class Window(CreatedAtMixin, Base):
    __tablename__ = "windows"
    __table_args__ = (
        UniqueConstraint("recording_id", "first_seq"),
        CheckConstraint(in_list("status", WindowStatus), name="status_known"),
        CheckConstraint("first_seq <= last_seq", name="seq_order"),
        CheckConstraint("ends_at >= starts_at", name="time_order"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        Index(
            "ix_windows_claimable",
            "id",
            postgresql_where=text(in_list("status", WINDOW_QUEUE_STATUSES)),
        ),
    )

    id: Mapped[int] = identity_pk()
    recording_id: Mapped[int] = mapped_column(ForeignKey("recordings.id", ondelete="CASCADE"))
    first_seq: Mapped[int] = mapped_column(Integer)
    last_seq: Mapped[int] = mapped_column(Integer)
    starts_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    ends_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    offset_map: Mapped[list[Any]] = mapped_column(JSONB, server_default=empty_json_array())
    status: Mapped[str] = mapped_column(Text, server_default=WindowStatus.PENDING.value)
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    locked_until: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    last_error: Mapped[str | None] = mapped_column(Text)
    processed_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)

    recording: Mapped[Recording] = relationship(back_populates="windows")
    utterances: Mapped[list[Utterance]] = relationship(
        back_populates="window", cascade="all, delete-orphan", passive_deletes=True
    )


class Segment(CreatedAtMixin, Base):
    __tablename__ = "segments"
    __table_args__ = (
        CheckConstraint("ends_at >= starts_at", name="time_order"),
        Index("ix_segments_recording_id_starts_at", "recording_id", "starts_at"),
        Index("ix_segments_starts_at", "starts_at"),
        Index("ix_segments_summary_fts", "summary_fts", postgresql_using="gin"),
        Index("ix_segments_names_unchecked", "ends_at", postgresql_where=text("names_checked_at IS NULL")),
    )

    id: Mapped[int] = identity_pk()
    recording_id: Mapped[int] = mapped_column(ForeignKey("recordings.id", ondelete="CASCADE"))
    starts_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    ends_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    summary: Mapped[str | None] = mapped_column(Text)
    key_facts: Mapped[list[Any]] = mapped_column(JSONB, server_default=empty_json_array())
    names_checked_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)  # NULL: to read for names (#25)
    summary_fts: Mapped[str] = mapped_column(
        TSVECTOR, Computed(FRENCH_TSVECTOR.format(column="summary"), persisted=True)
    )

    recording: Mapped[Recording] = relationship(back_populates="segments")
    utterances: Mapped[list[Utterance]] = relationship(
        back_populates="segment", cascade="all, delete-orphan", passive_deletes=True
    )
    events: Mapped[list[Event]] = relationship(
        back_populates="segment", cascade="all, delete-orphan", passive_deletes=True
    )
    embeddings: Mapped[list[TextEmbedding]] = relationship(
        back_populates="segment", cascade="all, delete-orphan", passive_deletes=True
    )


class Utterance(CreatedAtMixin, Base):
    __tablename__ = "utterances"
    __table_args__ = (
        CheckConstraint("ends_at >= starts_at", name="time_order"),
        CheckConstraint("speaker_slot IS NULL OR speaker_slot >= 0", name="speaker_slot_non_negative"),
        Index("ix_utterances_starts_at", "starts_at"),
        Index("ix_utterances_window_id", "window_id"),
        Index("ix_utterances_segment_id", "segment_id"),
        Index("ix_utterances_voice_id", "voice_id"),
        Index("ix_utterances_fts", "fts", postgresql_using="gin"),
    )

    id: Mapped[int] = identity_pk()
    window_id: Mapped[int] = mapped_column(ForeignKey("windows.id", ondelete="CASCADE"))
    segment_id: Mapped[int | None] = mapped_column(ForeignKey("segments.id", ondelete="CASCADE"))
    voice_id: Mapped[int | None] = mapped_column(ForeignKey("voices.id", ondelete="SET NULL"))
    speaker_slot: Mapped[int | None] = mapped_column(SmallInteger)
    starts_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    ends_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    text: Mapped[str] = mapped_column(Text)
    words: Mapped[list[Any]] = mapped_column(JSONB, server_default=empty_json_array())
    fts: Mapped[str] = mapped_column(TSVECTOR, Computed(FRENCH_TSVECTOR.format(column="text"), persisted=True))

    window: Mapped[Window] = relationship(back_populates="utterances")
    segment: Mapped[Segment | None] = relationship(back_populates="utterances")
    voice: Mapped[Voice | None] = relationship()


class Event(CreatedAtMixin, Base):
    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_segment_id", "segment_id"),
        Index("ix_events_when_at", "when_at", postgresql_where=text("when_at IS NOT NULL")),
    )

    id: Mapped[int] = identity_pk()
    segment_id: Mapped[int] = mapped_column(ForeignKey("segments.id", ondelete="CASCADE"))
    what: Mapped[str] = mapped_column(Text)
    when_text: Mapped[str | None] = mapped_column(Text)
    when_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)

    segment: Mapped[Segment] = relationship(back_populates="events")
