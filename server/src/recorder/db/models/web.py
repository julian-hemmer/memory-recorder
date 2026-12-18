from __future__ import annotations

from datetime import datetime

from sqlalchemy import Index, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..base import TIMESTAMPTZ, Base, CreatedAtMixin


class WebSession(CreatedAtMixin, Base):
    """A login of the web UI. The cookie holds the id; deleting the row logs that browser out."""

    __tablename__ = "web_sessions"
    __table_args__ = (Index("ix_web_sessions_expires_at", "expires_at"),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    password_tag: Mapped[str] = mapped_column(Text)  # fingerprint of the password hash: a new password ends the session
