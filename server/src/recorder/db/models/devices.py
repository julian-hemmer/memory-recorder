from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, Text, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..base import TIMESTAMPTZ, Base, CreatedAtMixin, identity_pk

if TYPE_CHECKING:
    from .pipeline import Chunk, Segment, Window


class Device(CreatedAtMixin, Base):
    __tablename__ = "devices"
    __table_args__ = (
        CheckConstraint("id ~ '^[A-Za-z0-9_-]{1,64}$'", name="id_format"),
        CheckConstraint("battery_mv IS NULL OR battery_mv >= 0", name="battery_mv_non_negative"),
        CheckConstraint("dropped_chunks IS NULL OR dropped_chunks >= 0", name="dropped_chunks_non_negative"),
        CheckConstraint("buffer_ready IS NULL OR buffer_ready >= 0", name="buffer_ready_non_negative"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    relay_id: Mapped[str | None] = mapped_column(Text)
    firmware_version: Mapped[str | None] = mapped_column(Text)
    battery_mv: Mapped[int | None] = mapped_column(Integer)
    dropped_chunks: Mapped[int | None] = mapped_column(Integer)
    buffer_ready: Mapped[int | None] = mapped_column(Integer)
    muted: Mapped[bool] = mapped_column(Boolean, server_default=false())
    sleep_until: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    last_seen_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)

    recordings: Mapped[list[Recording]] = relationship(
        back_populates="device", cascade="all, delete-orphan", passive_deletes=True
    )


class Recording(CreatedAtMixin, Base):
    __tablename__ = "recordings"
    __table_args__ = (
        UniqueConstraint("device_id", "boot_id"),
        CheckConstraint("boot_id ~ '^[0-9a-f]{8}$'", name="boot_id_format"),
        Index("ix_recordings_device_id_started_at", "device_id", "started_at"),
    )

    id: Mapped[int] = identity_pk()
    device_id: Mapped[str] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"))
    boot_id: Mapped[str] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    timezone: Mapped[str] = mapped_column(Text)

    device: Mapped[Device] = relationship(back_populates="recordings")
    chunks: Mapped[list[Chunk]] = relationship(
        back_populates="recording", cascade="all, delete-orphan", passive_deletes=True
    )
    windows: Mapped[list[Window]] = relationship(
        back_populates="recording", cascade="all, delete-orphan", passive_deletes=True
    )
    segments: Mapped[list[Segment]] = relationship(
        back_populates="recording", cascade="all, delete-orphan", passive_deletes=True
    )
