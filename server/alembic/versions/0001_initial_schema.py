"""initial schema

Revision ID: 0001
Revises: 
Create Date: 2026-12-07 23:15:24.406792
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import pgvector.sqlalchemy
from sqlalchemy.dialects import postgresql

revision: str = '0001'
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


SEGMENT_LABELS_VIEW = """
CREATE VIEW segment_labels AS
SELECT DISTINCT ON (segment_id) segment_id, true_type, predicted_type, run_id, created_at
FROM classification_feedback
ORDER BY segment_id, created_at DESC, id DESC
"""


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table('ask_log',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('asked_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('now_override', sa.DateTime(timezone=True), nullable=True),
    sa.Column('question', sa.Text(), nullable=False),
    sa.Column('answer', sa.Text(), nullable=True),
    sa.Column('cited_segment_ids', postgresql.ARRAY(sa.BigInteger()), nullable=True),
    sa.Column('model', sa.Text(), nullable=True),
    sa.Column('latency_ms', sa.Integer(), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('classification_runs',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('model', sa.Text(), nullable=False),
    sa.Column('prompt', sa.Text(), nullable=False),
    sa.Column('prompt_hash', sa.String(length=16), nullable=False),
    sa.Column('params', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('uq_classification_runs_active', 'classification_runs', ['is_active'], unique=True, postgresql_where=sa.text('is_active'))
    op.create_table('devices',
    sa.Column('id', sa.String(length=64), nullable=False),
    sa.Column('muted', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('sleep_until', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_battery_mv', sa.Integer(), nullable=True),
    sa.Column('last_rssi', sa.Integer(), nullable=True),
    sa.Column('last_dropped_chunks', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('speakers',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('unknown_no', sa.Integer(), nullable=True),
    sa.Column('consent', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('consent_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("kind in ('self','person','unknown')", name='ck_speakers_kind'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('unknown_no')
    )
    op.create_table('recordings',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('device_id', sa.String(length=64), nullable=False),
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.Column('boot_id', sa.String(length=32), nullable=False),
    sa.Column('label', sa.Text(), nullable=True),
    sa.Column('source_sha256', sa.String(length=64), nullable=True),
    sa.Column('scenario', sa.String(length=16), nullable=True),
    sa.Column('replaces_id', sa.BigInteger(), nullable=True),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('final_received', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("scenario is null or scenario in ('work','personal','mixed')", name='ck_recordings_scenario'),
    sa.CheckConstraint("source in ('wav','device')", name='ck_recordings_source'),
    sa.ForeignKeyConstraint(['device_id'], ['devices.id'], ),
    sa.ForeignKeyConstraint(['replaces_id'], ['recordings.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('device_id', 'boot_id', name='uq_recordings_device_boot')
    )
    op.create_index(op.f('ix_recordings_source_sha256'), 'recordings', ['source_sha256'], unique=False)
    op.create_table('windows',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('recording_id', sa.BigInteger(), nullable=False),
    sa.Column('first_seq', sa.Integer(), nullable=False),
    sa.Column('last_seq', sa.Integer(), nullable=False),
    sa.Column('start_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('end_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('audio_s', sa.Float(), nullable=False),
    sa.Column('speech_s', sa.Float(), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('attempt', sa.SmallInteger(), server_default=sa.text('1'), nullable=False),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('stt_model', sa.Text(), nullable=True),
    sa.Column('stt_params', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('diar_model', sa.Text(), nullable=True),
    sa.Column('timings', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status in ('processing','done','failed')", name='ck_windows_status'),
    sa.ForeignKeyConstraint(['recording_id'], ['recordings.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_windows_recording_id'), 'windows', ['recording_id'], unique=False)
    op.create_table('segments',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('recording_id', sa.BigInteger(), nullable=False),
    sa.Column('window_id', sa.BigInteger(), nullable=False),
    sa.Column('start_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('end_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('word_count', sa.Integer(), nullable=False),
    sa.Column('tsv', postgresql.TSVECTOR(), sa.Computed("to_tsvector('french', text)", persisted=True), nullable=False),
    sa.Column('type', sa.String(length=16), nullable=True),
    sa.Column('type_confidence', sa.Float(), nullable=True),
    sa.Column('classification_id', sa.BigInteger(), nullable=True),
    sa.Column('importance', sa.SmallInteger(), nullable=True),
    sa.Column('summary', sa.Text(), nullable=True),
    sa.Column('facts', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('summary_model', sa.Text(), nullable=True),
    sa.Column('summary_prompt_hash', sa.String(length=16), nullable=True),
    sa.Column('redacted', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("type is null or type in ('work','personal')", name='ck_segments_type'),
    sa.ForeignKeyConstraint(['recording_id'], ['recordings.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['window_id'], ['windows.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_segments_recording_id'), 'segments', ['recording_id'], unique=False)
    op.create_index(op.f('ix_segments_start_at'), 'segments', ['start_at'], unique=False)
    op.create_index('ix_segments_tsv', 'segments', ['tsv'], unique=False, postgresql_using='gin')
    op.create_index(op.f('ix_segments_window_id'), 'segments', ['window_id'], unique=False)
    op.create_table('speaker_embeddings',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('speaker_id', sa.BigInteger(), nullable=False),
    sa.Column('model', sa.Text(), nullable=False),
    sa.Column('vec', pgvector.sqlalchemy.vector.VECTOR(), nullable=False),
    sa.Column('context', sa.Text(), nullable=True),
    sa.Column('quality', sa.Float(), nullable=True),
    sa.Column('source_window_id', sa.BigInteger(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['source_window_id'], ['windows.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['speaker_id'], ['speakers.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_speaker_embeddings_speaker_id'), 'speaker_embeddings', ['speaker_id'], unique=False)
    op.create_table('classification_feedback',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('segment_id', sa.BigInteger(), nullable=False),
    sa.Column('predicted_type', sa.String(length=16), nullable=True),
    sa.Column('run_id', sa.BigInteger(), nullable=True),
    sa.Column('true_type', sa.String(length=16), nullable=False),
    sa.Column('carried_over', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("predicted_type is null or predicted_type in ('work','personal')", name='ck_feedback_pred'),
    sa.CheckConstraint("true_type in ('work','personal','unclear')", name='ck_feedback_true_type'),
    sa.ForeignKeyConstraint(['run_id'], ['classification_runs.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['segment_id'], ['segments.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_classification_feedback_segment_id'), 'classification_feedback', ['segment_id'], unique=False)
    op.create_table('classifications',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('run_id', sa.BigInteger(), nullable=False),
    sa.Column('segment_id', sa.BigInteger(), nullable=False),
    sa.Column('type', sa.String(length=16), nullable=False),
    sa.Column('type_confidence', sa.Float(), nullable=False),
    sa.Column('rationale', sa.Text(), nullable=True),
    sa.Column('raw', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('latency_ms', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("type in ('work','personal')", name='ck_classifications_type'),
    sa.ForeignKeyConstraint(['run_id'], ['classification_runs.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['segment_id'], ['segments.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('run_id', 'segment_id', name='uq_classifications_run_segment')
    )
    op.create_index(op.f('ix_classifications_run_id'), 'classifications', ['run_id'], unique=False)
    op.create_index(op.f('ix_classifications_segment_id'), 'classifications', ['segment_id'], unique=False)
    op.create_foreign_key('fk_segments_classification', 'segments', 'classifications', ['classification_id'], ['id'], ondelete='SET NULL')
    op.create_table('events',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('segment_id', sa.BigInteger(), nullable=False),
    sa.Column('what', sa.Text(), nullable=False),
    sa.Column('when_text', sa.Text(), nullable=True),
    sa.Column('when_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('has_time', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['segment_id'], ['segments.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_events_segment_id'), 'events', ['segment_id'], unique=False)
    op.create_index(op.f('ix_events_when_at'), 'events', ['when_at'], unique=False)
    op.create_table('text_embeddings',
    sa.Column('segment_id', sa.BigInteger(), nullable=False),
    sa.Column('model', sa.Text(), nullable=False),
    sa.Column('vec', pgvector.sqlalchemy.vector.VECTOR(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['segment_id'], ['segments.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('segment_id', 'model')
    )
    op.create_table('utterances',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('segment_id', sa.BigInteger(), nullable=False),
    sa.Column('window_id', sa.BigInteger(), nullable=False),
    sa.Column('start_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('end_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('avg_logprob', sa.Float(), nullable=True),
    sa.Column('no_speech_prob', sa.Float(), nullable=True),
    sa.Column('words', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('speaker_id', sa.BigInteger(), nullable=True),
    sa.Column('speaker_confidence', sa.Float(), nullable=True),
    sa.Column('speaker_uncertain', sa.Boolean(), nullable=True),
    sa.Column('diar_label', sa.String(length=32), nullable=True),
    sa.ForeignKeyConstraint(['segment_id'], ['segments.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['speaker_id'], ['speakers.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['window_id'], ['windows.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_utterances_segment_id'), 'utterances', ['segment_id'], unique=False)
    op.create_index(op.f('ix_utterances_speaker_id'), 'utterances', ['speaker_id'], unique=False)
    op.create_index(op.f('ix_utterances_window_id'), 'utterances', ['window_id'], unique=False)
    # the ground truth: latest 👍/👎 per segment
    op.execute(SEGMENT_LABELS_VIEW)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS segment_labels")
    op.drop_constraint('fk_segments_classification', 'segments', type_='foreignkey')
    op.drop_index(op.f('ix_utterances_window_id'), table_name='utterances')
    op.drop_index(op.f('ix_utterances_speaker_id'), table_name='utterances')
    op.drop_index(op.f('ix_utterances_segment_id'), table_name='utterances')
    op.drop_table('utterances')
    op.drop_table('text_embeddings')
    op.drop_index(op.f('ix_events_when_at'), table_name='events')
    op.drop_index(op.f('ix_events_segment_id'), table_name='events')
    op.drop_table('events')
    op.drop_index(op.f('ix_classifications_segment_id'), table_name='classifications')
    op.drop_index(op.f('ix_classifications_run_id'), table_name='classifications')
    op.drop_table('classifications')
    op.drop_index(op.f('ix_classification_feedback_segment_id'), table_name='classification_feedback')
    op.drop_table('classification_feedback')
    op.drop_index(op.f('ix_speaker_embeddings_speaker_id'), table_name='speaker_embeddings')
    op.drop_table('speaker_embeddings')
    op.drop_index(op.f('ix_segments_window_id'), table_name='segments')
    op.drop_index('ix_segments_tsv', table_name='segments', postgresql_using='gin')
    op.drop_index(op.f('ix_segments_start_at'), table_name='segments')
    op.drop_index(op.f('ix_segments_recording_id'), table_name='segments')
    op.drop_table('segments')
    op.drop_index(op.f('ix_windows_recording_id'), table_name='windows')
    op.drop_table('windows')
    op.drop_index(op.f('ix_recordings_source_sha256'), table_name='recordings')
    op.drop_table('recordings')
    op.drop_table('speakers')
    op.drop_table('devices')
    op.drop_index('uq_classification_runs_active', table_name='classification_runs', postgresql_where=sa.text('is_active'))
    op.drop_table('classification_runs')
    op.drop_table('ask_log')
