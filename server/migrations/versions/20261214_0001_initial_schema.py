"""initial schema"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import VECTOR
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "devices",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("relay_id", sa.Text(), nullable=True),
        sa.Column("firmware_version", sa.Text(), nullable=True),
        sa.Column("battery_mv", sa.Integer(), nullable=True),
        sa.Column("dropped_chunks", sa.Integer(), nullable=True),
        sa.Column("buffer_ready", sa.Integer(), nullable=True),
        sa.Column("muted", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("sleep_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("id ~ '^[A-Za-z0-9_-]{1,64}$'", name=op.f("ck_devices_id_format")),
        sa.CheckConstraint("battery_mv IS NULL OR battery_mv >= 0", name=op.f("ck_devices_battery_mv_non_negative")),
        sa.CheckConstraint(
            "buffer_ready IS NULL OR buffer_ready >= 0", name=op.f("ck_devices_buffer_ready_non_negative")
        ),
        sa.CheckConstraint(
            "dropped_chunks IS NULL OR dropped_chunks >= 0", name=op.f("ck_devices_dropped_chunks_non_negative")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_devices")),
    )
    op.create_table(
        "voices",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("is_owner", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("consent_given_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("name IS NULL OR name ~ '\\S'", name=op.f("ck_voices_name_not_blank")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_voices")),
    )
    op.create_index("uq_voices_single_owner", "voices", ["is_owner"], unique=True, postgresql_where=sa.text("is_owner"))
    op.create_table(
        "recordings",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("device_id", sa.Text(), nullable=False),
        sa.Column("boot_id", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("timezone", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("boot_id ~ '^[0-9a-f]{8}$'", name=op.f("ck_recordings_boot_id_format")),
        sa.ForeignKeyConstraint(
            ["device_id"], ["devices.id"], name=op.f("fk_recordings_device_id_devices"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recordings")),
        sa.UniqueConstraint("device_id", "boot_id", name=op.f("uq_recordings_device_id_boot_id")),
    )
    op.create_index("ix_recordings_device_id_started_at", "recordings", ["device_id", "started_at"], unique=False)
    op.create_table(
        "segments",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("recording_id", sa.BigInteger(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column(
            "key_facts", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
        sa.Column(
            "summary_fts",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('french', coalesce(summary, ''))", persisted=True),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("ends_at >= starts_at", name=op.f("ck_segments_time_order")),
        sa.ForeignKeyConstraint(
            ["recording_id"], ["recordings.id"], name=op.f("fk_segments_recording_id_recordings"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_segments")),
    )
    op.create_index("ix_segments_recording_id_starts_at", "segments", ["recording_id", "starts_at"], unique=False)
    op.create_index("ix_segments_starts_at", "segments", ["starts_at"], unique=False)
    op.create_index("ix_segments_summary_fts", "segments", ["summary_fts"], unique=False, postgresql_using="gin")
    op.create_table(
        "windows",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("recording_id", sa.BigInteger(), nullable=False),
        sa.Column("first_seq", sa.Integer(), nullable=False),
        sa.Column("last_seq", sa.Integer(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "offset_map", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
        sa.Column("status", sa.Text(), server_default="pending", nullable=False),
        sa.Column("attempts", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'done', 'failed')", name=op.f("ck_windows_status_known")
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_windows_attempts_non_negative")),
        sa.CheckConstraint("ends_at >= starts_at", name=op.f("ck_windows_time_order")),
        sa.CheckConstraint("first_seq <= last_seq", name=op.f("ck_windows_seq_order")),
        sa.ForeignKeyConstraint(
            ["recording_id"], ["recordings.id"], name=op.f("fk_windows_recording_id_recordings"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_windows")),
        sa.UniqueConstraint("recording_id", "first_seq", name=op.f("uq_windows_recording_id_first_seq")),
    )
    op.create_index(
        "ix_windows_claimable",
        "windows",
        ["id"],
        unique=False,
        postgresql_where=sa.text("status IN ('pending', 'processing')"),
    )
    op.create_table(
        "events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("segment_id", sa.BigInteger(), nullable=False),
        sa.Column("what", sa.Text(), nullable=False),
        sa.Column("when_text", sa.Text(), nullable=True),
        sa.Column("when_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["segment_id"], ["segments.id"], name=op.f("fk_events_segment_id_segments"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_events")),
    )
    op.create_index("ix_events_segment_id", "events", ["segment_id"], unique=False)
    op.create_index(
        "ix_events_when_at", "events", ["when_at"], unique=False, postgresql_where=sa.text("when_at IS NOT NULL")
    )
    op.create_table(
        "text_embeddings",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("segment_id", sa.BigInteger(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("embedding", VECTOR(), nullable=False),
        sa.Column("dimensions", sa.Integer(), sa.Computed("vector_dims(embedding)", persisted=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("model <> ''", name=op.f("ck_text_embeddings_model_not_blank")),
        sa.CheckConstraint(
            "model <> 'bge-m3' OR vector_dims(embedding) = 1024", name=op.f("ck_text_embeddings_bge_m3_dimensions")
        ),
        sa.ForeignKeyConstraint(
            ["segment_id"], ["segments.id"], name=op.f("fk_text_embeddings_segment_id_segments"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_text_embeddings")),
        sa.UniqueConstraint("segment_id", "model", name=op.f("uq_text_embeddings_segment_id_model")),
    )
    op.create_index(
        "ix_text_embeddings_bge_m3_hnsw",
        "text_embeddings",
        [sa.literal_column("(embedding::vector(1024)) vector_cosine_ops")],
        unique=False,
        postgresql_using="hnsw",
        postgresql_where=sa.text("model = 'bge-m3'"),
    )
    op.create_table(
        "utterances",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("window_id", sa.BigInteger(), nullable=False),
        sa.Column("segment_id", sa.BigInteger(), nullable=True),
        sa.Column("voice_id", sa.BigInteger(), nullable=True),
        sa.Column("speaker_slot", sa.SmallInteger(), nullable=True),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column(
            "words", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
        sa.Column(
            "fts",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('french', coalesce(text, ''))", persisted=True),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("ends_at >= starts_at", name=op.f("ck_utterances_time_order")),
        sa.CheckConstraint(
            "speaker_slot IS NULL OR speaker_slot >= 0", name=op.f("ck_utterances_speaker_slot_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["segment_id"], ["segments.id"], name=op.f("fk_utterances_segment_id_segments"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["voice_id"], ["voices.id"], name=op.f("fk_utterances_voice_id_voices"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["window_id"], ["windows.id"], name=op.f("fk_utterances_window_id_windows"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_utterances")),
    )
    op.create_index("ix_utterances_fts", "utterances", ["fts"], unique=False, postgresql_using="gin")
    op.create_index("ix_utterances_segment_id", "utterances", ["segment_id"], unique=False)
    op.create_index("ix_utterances_starts_at", "utterances", ["starts_at"], unique=False)
    op.create_index("ix_utterances_voice_id", "utterances", ["voice_id"], unique=False)
    op.create_index("ix_utterances_window_id", "utterances", ["window_id"], unique=False)
    op.create_table(
        "name_evidence",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("voice_id", sa.BigInteger(), nullable=False),
        sa.Column("segment_id", sa.BigInteger(), nullable=False),
        sa.Column("utterance_id", sa.BigInteger(), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("cue", sa.Text(), nullable=False),
        sa.Column("confidence", sa.REAL(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "cue IN ('addressed', 'introduced', 'self_introduced')", name=op.f("ck_name_evidence_cue_known")
        ),
        sa.CheckConstraint(
            "confidence IS NULL OR confidence BETWEEN 0 AND 1", name=op.f("ck_name_evidence_confidence_range")
        ),
        sa.CheckConstraint("name ~ '\\S'", name=op.f("ck_name_evidence_name_not_blank")),
        sa.ForeignKeyConstraint(
            ["segment_id"], ["segments.id"], name=op.f("fk_name_evidence_segment_id_segments"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["utterance_id"],
            ["utterances.id"],
            name=op.f("fk_name_evidence_utterance_id_utterances"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["voice_id"], ["voices.id"], name=op.f("fk_name_evidence_voice_id_voices"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_name_evidence")),
    )
    op.create_index("ix_name_evidence_segment_id", "name_evidence", ["segment_id"], unique=False)
    op.create_index("ix_name_evidence_utterance_id", "name_evidence", ["utterance_id"], unique=False)
    op.create_index("ix_name_evidence_voice_id_name", "name_evidence", ["voice_id", "name"], unique=False)
    op.create_table(
        "voice_embeddings",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("voice_id", sa.BigInteger(), nullable=False),
        sa.Column("utterance_id", sa.BigInteger(), nullable=True),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("embedding", VECTOR(), nullable=False),
        sa.Column("dimensions", sa.Integer(), sa.Computed("vector_dims(embedding)", persisted=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("model <> ''", name=op.f("ck_voice_embeddings_model_not_blank")),
        sa.ForeignKeyConstraint(
            ["utterance_id"],
            ["utterances.id"],
            name=op.f("fk_voice_embeddings_utterance_id_utterances"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["voice_id"], ["voices.id"], name=op.f("fk_voice_embeddings_voice_id_voices"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_voice_embeddings")),
    )
    op.create_index("ix_voice_embeddings_utterance_id", "voice_embeddings", ["utterance_id"], unique=False)
    op.create_index("ix_voice_embeddings_voice_id_model", "voice_embeddings", ["voice_id", "model"], unique=False)


def downgrade() -> None:
    op.drop_table("voice_embeddings")
    op.drop_table("name_evidence")
    op.drop_table("utterances")
    op.drop_table("text_embeddings")
    op.drop_table("events")
    op.drop_table("windows")
    op.drop_table("segments")
    op.drop_table("recordings")
    op.drop_table("voices")
    op.drop_table("devices")
