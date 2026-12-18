"""name suggestions: which conversations were read for names, and names refused for a voice"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # NULL: to read. The conversations recorded before this migration are read too.
    op.add_column("segments", sa.Column("names_checked_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "ix_segments_names_unchecked",
        "segments",
        ["ends_at"],
        postgresql_where=sa.text("names_checked_at IS NULL"),
    )
    op.add_column(
        "voices",
        sa.Column(
            "rejected_names",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("voices", "rejected_names")
    op.drop_index("ix_segments_names_unchecked", table_name="segments")
    op.drop_column("segments", "names_checked_at")
