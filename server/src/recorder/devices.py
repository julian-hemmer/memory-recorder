"""What the web UI shows of the pins, and the two things it can ask of them: mute, and sleep until a time.

The relay passes both on at the next chunk (docs/protocol/ingest.md). The HTTP side is in api/devices.py.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from .db.models import Device


@dataclass(frozen=True)
class DeviceInfo:
    id: str
    last_seen_at: datetime | None
    battery_mv: int | None  # None or 0: unknown
    buffer_ready: int | None  # chunks waiting in the pin for an ACK
    dropped_chunks: int | None  # overwritten before an ACK, since the pin booted
    firmware_version: str | None
    muted: bool
    sleep_until: datetime | None


class Devices:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def all(self) -> list[DeviceInfo]:
        with self.sessions() as session:
            rows = session.scalars(select(Device).order_by(Device.id)).all()
            return [
                DeviceInfo(
                    id=row.id,
                    last_seen_at=row.last_seen_at,
                    battery_mv=row.battery_mv,
                    buffer_ready=row.buffer_ready,
                    dropped_chunks=row.dropped_chunks,
                    firmware_version=row.firmware_version,
                    muted=row.muted,
                    sleep_until=row.sleep_until,
                )
                for row in rows
            ]

    def set_muted(self, device_id: str, muted: bool) -> bool:
        """False when the device is unknown."""
        return self._set(device_id, muted=muted)

    def set_sleep_until(self, device_id: str, until: datetime | None) -> bool:
        """None cancels a sleep that has not been passed on yet. False when the device is unknown."""
        return self._set(device_id, sleep_until=until)

    def _set(self, device_id: str, **values: object) -> bool:
        with self.sessions.begin() as session:
            done = session.execute(update(Device).where(Device.id == device_id).values(**values).returning(Device.id))
            return done.scalar_one_or_none() is not None
