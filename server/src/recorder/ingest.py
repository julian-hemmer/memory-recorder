"""Storing one chunk: device state, deduplication, spool. The HTTP side is in api/ingest.py."""

from __future__ import annotations

import errno
import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from .audio.spool import Spool
from .db.models import Chunk, Device, Recording

MAX_SLEEP_S = 86_400  # longest SLEEP the pin accepts (docs/protocol/ble.md)


class SpoolFullError(Exception):
    """Too much audio is waiting to be transcribed: the relay must keep the chunk and retry."""


@dataclass(frozen=True)
class Contact:
    """A relay in touch with a pin, and what the pin last said about itself. None: not sent."""

    relay_id: str
    device_id: str
    battery_mv: int | None = None
    dropped_chunks: int | None = None
    buffer_ready: int | None = None


@dataclass(frozen=True)
class ChunkMeta:
    contact: Contact
    boot_id: str
    seq: int
    starts_at: datetime
    codec: str
    sample_rate: int
    n_samples: int
    gap_before: bool

    @property
    def device_id(self) -> str:
        return self.contact.device_id


@dataclass(frozen=True)
class Wanted:
    """What the web UI asks of the pin."""

    mute: bool
    sleep_s: int | None


@dataclass(frozen=True)
class IngestResult:
    accepted: bool
    dup: bool
    mute: bool
    sleep_s: int | None


def sleep_seconds(until: datetime | None, now: datetime) -> int | None:
    if until is None or until <= now:
        return None
    return min(math.ceil((until - now) / timedelta(seconds=1)), MAX_SLEEP_S)


class Ingestor:
    def __init__(self, sessions: sessionmaker[Session], spool: Spool, spool_max_bytes: int, timezone: str) -> None:
        self.sessions = sessions
        self.spool = spool
        self.spool_max_bytes = spool_max_bytes
        self.timezone = timezone

    def wanted(self, contact: Contact) -> Wanted:
        """For a muted pin: it sends no chunk whose answer could tell that it was unmuted."""
        now = datetime.now(UTC)
        with self.sessions.begin() as session:
            muted, sleep_until = self._touch_device(session, contact, now)
        return Wanted(mute=muted, sleep_s=sleep_seconds(sleep_until, now))

    def store(self, meta: ChunkMeta, body: bytes) -> IngestResult:
        """Record the chunk and spool its audio. Once this returns, the relay may ACK the chunk to the pin."""
        now = datetime.now(UTC)
        # Its own transaction: the device was in contact even when the chunk is then refused.
        with self.sessions.begin() as session:
            muted, sleep_until = self._touch_device(session, meta.contact, now)

        def result(*, accepted: bool, dup: bool) -> IngestResult:
            return IngestResult(accepted=accepted, dup=dup, mute=muted, sleep_s=sleep_seconds(sleep_until, now))

        if muted:
            return result(accepted=False, dup=False)

        written = None
        try:
            with self.sessions.begin() as session:
                # A concurrent request for the same chunk waits here until this transaction ends.
                if not self._insert_chunk(session, meta):
                    return result(accepted=True, dup=True)
                if self.spool.used_bytes() + len(body) > self.spool_max_bytes:
                    raise SpoolFullError
                path = self.spool.path(meta.device_id, meta.boot_id, meta.seq)
                self.spool.write(path, body)
                written = path
        except OSError as error:
            if error.errno == errno.ENOSPC:
                raise SpoolFullError from error
            raise
        except Exception:
            # The commit failed, so the chunk is not recorded: do not leave its audio behind.
            if written is not None:
                written.unlink(missing_ok=True)
            raise
        return result(accepted=True, dup=False)

    def _touch_device(self, session: Session, contact: Contact, now: datetime) -> tuple[bool, datetime | None]:
        telemetry = {
            "battery_mv": contact.battery_mv,
            "dropped_chunks": contact.dropped_chunks,
            "buffer_ready": contact.buffer_ready,
        }
        values = {"relay_id": contact.relay_id, "last_seen_at": now}
        values |= {name: value for name, value in telemetry.items() if value is not None}
        statement = (
            insert(Device)
            .values(id=contact.device_id, **values)
            .on_conflict_do_update(index_elements=[Device.id], set_=values)
            .returning(Device.muted, Device.sleep_until)
        )
        muted, sleep_until = session.execute(statement).one()
        return muted, sleep_until

    def _insert_chunk(self, session: Session, meta: ChunkMeta) -> bool:
        """False when (device, boot, seq) is already known."""
        recording = insert(Recording).values(
            device_id=meta.device_id, boot_id=meta.boot_id, started_at=meta.starts_at, timezone=self.timezone
        )
        session.execute(recording.on_conflict_do_nothing(index_elements=[Recording.device_id, Recording.boot_id]))
        # Locks the recording; chunks can arrive out of order, so keep the earliest start.
        row = session.execute(
            select(Recording)
            .where(Recording.device_id == meta.device_id, Recording.boot_id == meta.boot_id)
            .with_for_update()
        ).scalar_one()
        inserted = session.execute(
            insert(Chunk)
            .values(
                recording_id=row.id,
                seq=meta.seq,
                starts_at=meta.starts_at,
                codec=meta.codec,
                sample_rate=meta.sample_rate,
                n_samples=meta.n_samples,
                gap_before=meta.gap_before,
            )
            .on_conflict_do_nothing(index_elements=[Chunk.recording_id, Chunk.seq])
            .returning(Chunk.seq)
        ).scalar_one_or_none()
        if inserted is None:
            return False
        row.started_at = min(row.started_at, meta.starts_at)
        return True
