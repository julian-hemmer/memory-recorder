"""Database schema. Raw audio is never stored: only text, metadata and embeddings.

Vector columns have no fixed dimension and every embedding row records its `model`, so changing an
embedding model means re-embedding rather than migrating. Speaker tables/columns exist from the start
(phase 1b fills them).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    column,
    table,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text as sql_text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

TYPES = ("work", "personal")
LABELS = ("work", "personal", "unclear")
SCENARIOS = ("work", "personal", "mixed")


class Base(DeclarativeBase):
    pass


def _now() -> Any:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Device(Base):
    __tablename__ = "devices"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    muted: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sql_text("false"))
    sleep_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_battery_mv: Mapped[int | None] = mapped_column(Integer)
    last_rssi: Mapped[int | None] = mapped_column(Integer)
    last_dropped_chunks: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _now()


class Recording(Base):
    """One WAV file sent from the PC (phase 1) or one device boot session (phase 3)."""

    __tablename__ = "recordings"
    __table_args__ = (
        UniqueConstraint("device_id", "boot_id", name="uq_recordings_device_boot"),
        CheckConstraint("source in ('wav','device')", name="ck_recordings_source"),
        CheckConstraint("scenario is null or scenario in ('work','personal','mixed')", name="ck_recordings_scenario"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    device_id: Mapped[str] = mapped_column(ForeignKey("devices.id"), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    boot_id: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str | None] = mapped_column(Text)
    source_sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    scenario: Mapped[str | None] = mapped_column(String(16))
    # set by `send_wav.py --replace`: labels are carried over from this recording, then it is deleted
    replaces_id: Mapped[int | None] = mapped_column(ForeignKey("recordings.id", ondelete="SET NULL"))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    final_received: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sql_text("false"))
    created_at: Mapped[datetime] = _now()

    windows: Mapped[list[Window]] = relationship(back_populates="recording", passive_deletes=True)


class Window(Base):
    """A batch of chunks (5-10 min) transcribed together. The audio itself is never stored."""

    __tablename__ = "windows"
    __table_args__ = (CheckConstraint("status in ('processing','done','failed')", name="ck_windows_status"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    recording_id: Mapped[int] = mapped_column(ForeignKey("recordings.id", ondelete="CASCADE"), index=True)
    first_seq: Mapped[int] = mapped_column(Integer)
    last_seq: Mapped[int] = mapped_column(Integer)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    audio_s: Mapped[float] = mapped_column(Float)
    speech_s: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    attempt: Mapped[int] = mapped_column(SmallInteger, default=1, server_default=sql_text("1"))
    error: Mapped[str | None] = mapped_column(Text)
    stt_model: Mapped[str | None] = mapped_column(Text)
    stt_params: Mapped[dict | None] = mapped_column(JSONB)
    diar_model: Mapped[str | None] = mapped_column(Text)  # phase 1b
    timings: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _now()

    recording: Mapped[Recording] = relationship(back_populates="windows")


class Speaker(Base):
    """Phase 1b. Named profiles only for people who agreed; everyone else stays 'Unknown #N'."""

    __tablename__ = "speakers"
    __table_args__ = (CheckConstraint("kind in ('self','person','unknown')", name="ck_speakers_kind"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    unknown_no: Mapped[int | None] = mapped_column(Integer, unique=True)
    consent: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sql_text("false"))
    consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()


class SpeakerEmbedding(Base):
    """Phase 1b. Voice embeddings only, never voice audio. Several per person (quiet room, bar...)."""

    __tablename__ = "speaker_embeddings"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    speaker_id: Mapped[int] = mapped_column(ForeignKey("speakers.id", ondelete="CASCADE"), index=True)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    vec: Mapped[Any] = mapped_column(Vector(), nullable=False)
    context: Mapped[str | None] = mapped_column(Text)
    quality: Mapped[float | None] = mapped_column(Float)
    source_window_id: Mapped[int | None] = mapped_column(ForeignKey("windows.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _now()


class Segment(Base):
    """The classification unit: consecutive utterances grouped into a ~30 s - 3 min block."""

    __tablename__ = "segments"
    __table_args__ = (
        CheckConstraint("type is null or type in ('work','personal')", name="ck_segments_type"),
        Index("ix_segments_tsv", "tsv", postgresql_using="gin"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    recording_id: Mapped[int] = mapped_column(ForeignKey("recordings.id", ondelete="CASCADE"), index=True)
    window_id: Mapped[int] = mapped_column(ForeignKey("windows.id", ondelete="CASCADE"), index=True)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    word_count: Mapped[int] = mapped_column(Integer, nullable=False)
    tsv: Mapped[Any] = mapped_column(TSVECTOR, Computed("to_tsvector('french', text)", persisted=True))
    # denormalized from the active classification run (timeline + filter)
    type: Mapped[str | None] = mapped_column(String(16))
    type_confidence: Mapped[float | None] = mapped_column(Float)
    classification_id: Mapped[int | None] = mapped_column(
        ForeignKey("classifications.id", ondelete="SET NULL", use_alter=True, name="fk_segments_classification")
    )
    # from the summarize step
    importance: Mapped[int | None] = mapped_column(SmallInteger)
    summary: Mapped[str | None] = mapped_column(Text)
    facts: Mapped[list | None] = mapped_column(JSONB)
    summary_model: Mapped[str | None] = mapped_column(Text)
    summary_prompt_hash: Mapped[str | None] = mapped_column(String(16))
    redacted: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sql_text("false"))
    created_at: Mapped[datetime] = _now()

    utterances: Mapped[list[Utterance]] = relationship(
        back_populates="segment", order_by="Utterance.start_at", passive_deletes=True
    )
    events: Mapped[list[Event]] = relationship(back_populates="segment", passive_deletes=True)


class Utterance(Base):
    """One Whisper sentence. Speaker columns are filled in phase 1b."""

    __tablename__ = "utterances"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    segment_id: Mapped[int] = mapped_column(ForeignKey("segments.id", ondelete="CASCADE"), index=True)
    window_id: Mapped[int] = mapped_column(ForeignKey("windows.id", ondelete="CASCADE"), index=True)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    avg_logprob: Mapped[float | None] = mapped_column(Float)
    no_speech_prob: Mapped[float | None] = mapped_column(Float)
    words: Mapped[list | None] = mapped_column(JSONB)
    speaker_id: Mapped[int | None] = mapped_column(ForeignKey("speakers.id", ondelete="SET NULL"), index=True)
    speaker_confidence: Mapped[float | None] = mapped_column(Float)
    speaker_uncertain: Mapped[bool | None] = mapped_column(Boolean)
    diar_label: Mapped[str | None] = mapped_column(String(32))

    segment: Mapped[Segment] = relationship(back_populates="utterances")
    speaker: Mapped[Speaker | None] = relationship()


class ClassificationRun(Base):
    """One prompt/model/params combination. Exactly one run is active (used for new segments)."""

    __tablename__ = "classification_runs"
    __table_args__ = (
        Index("uq_classification_runs_active", "is_active", unique=True, postgresql_where=sql_text("is_active")),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_hash: Mapped[str] = mapped_column(String(16), nullable=False)
    params: Mapped[dict] = mapped_column(JSONB, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sql_text("false"))
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class Classification(Base):
    __tablename__ = "classifications"
    __table_args__ = (
        UniqueConstraint("run_id", "segment_id", name="uq_classifications_run_segment"),
        CheckConstraint("type in ('work','personal')", name="ck_classifications_type"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("classification_runs.id", ondelete="CASCADE"), index=True)
    segment_id: Mapped[int] = mapped_column(ForeignKey("segments.id", ondelete="CASCADE"), index=True)
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    type_confidence: Mapped[float] = mapped_column(Float, nullable=False)
    rationale: Mapped[str | None] = mapped_column(Text)
    raw: Mapped[dict | None] = mapped_column(JSONB)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _now()


class ClassificationFeedback(Base):
    """My 👍/👎. The latest row per segment is the ground truth (view segment_labels)."""

    __tablename__ = "classification_feedback"
    __table_args__ = (
        CheckConstraint("true_type in ('work','personal','unclear')", name="ck_feedback_true_type"),
        CheckConstraint("predicted_type is null or predicted_type in ('work','personal')", name="ck_feedback_pred"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    segment_id: Mapped[int] = mapped_column(ForeignKey("segments.id", ondelete="CASCADE"), index=True)
    predicted_type: Mapped[str | None] = mapped_column(String(16))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("classification_runs.id", ondelete="SET NULL"))
    true_type: Mapped[str] = mapped_column(String(16), nullable=False)
    carried_over: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sql_text("false"))
    created_at: Mapped[datetime] = _now()


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    segment_id: Mapped[int] = mapped_column(ForeignKey("segments.id", ondelete="CASCADE"), index=True)
    what: Mapped[str] = mapped_column(Text, nullable=False)
    when_text: Mapped[str | None] = mapped_column(Text)
    when_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    has_time: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sql_text("true"))
    created_at: Mapped[datetime] = _now()

    segment: Mapped[Segment] = relationship(back_populates="events")


class TextEmbedding(Base):
    __tablename__ = "text_embeddings"
    segment_id: Mapped[int] = mapped_column(ForeignKey("segments.id", ondelete="CASCADE"), primary_key=True)
    model: Mapped[str] = mapped_column(Text, primary_key=True)
    vec: Mapped[Any] = mapped_column(Vector(), nullable=False)
    created_at: Mapped[datetime] = _now()


class AskLog(Base):
    __tablename__ = "ask_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    asked_at: Mapped[datetime] = _now()
    now_override: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    question: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[str | None] = mapped_column(Text)
    cited_segment_ids: Mapped[list[int] | None] = mapped_column(ARRAY(BigInteger))
    model: Mapped[str | None] = mapped_column(Text)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)


# read-only view created by the migration: the latest label per segment
segment_labels = table("segment_labels", column("segment_id"), column("true_type"), column("predicted_type"),
                       column("run_id"), column("created_at"))
