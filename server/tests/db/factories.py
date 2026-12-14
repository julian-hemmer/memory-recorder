from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from recorder.db.models import Device, Recording, Segment, Utterance, Voice, Window

T0 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def make_device(session: Session, device_id: str = "pin-a1b2c3") -> Device:
    device = Device(id=device_id)
    session.add(device)
    session.flush()
    return device


def make_recording(session: Session, device: Device, boot_id: str = "3f9a01c2") -> Recording:
    recording = Recording(device_id=device.id, boot_id=boot_id, started_at=T0, timezone="Europe/Paris")
    session.add(recording)
    session.flush()
    return recording


def make_window(session: Session, recording: Recording, first_seq: int = 0, status: str = "pending") -> Window:
    window = Window(
        recording_id=recording.id,
        first_seq=first_seq,
        last_seq=first_seq + 17,
        starts_at=at(first_seq * 10),
        ends_at=at(first_seq * 10 + 180),
        status=status,
    )
    session.add(window)
    session.flush()
    return window


def make_segment(session: Session, recording: Recording, start: float = 0, end: float = 120) -> Segment:
    segment = Segment(recording_id=recording.id, starts_at=at(start), ends_at=at(end))
    session.add(segment)
    session.flush()
    return segment


def make_utterance(
    session: Session,
    window: Window,
    segment: Segment | None = None,
    voice: Voice | None = None,
    content: str = "bonjour tout le monde",
    start: float = 0,
) -> Utterance:
    utterance = Utterance(
        window_id=window.id,
        segment_id=segment.id if segment else None,
        voice_id=voice.id if voice else None,
        starts_at=at(start),
        ends_at=at(start + 3),
        text=content,
    )
    session.add(utterance)
    session.flush()
    return utterance


def make_voice(session: Session, name: str | None = None, is_owner: bool = False) -> Voice:
    voice = Voice(name=name, is_owner=is_owner)
    session.add(voice)
    session.flush()
    return voice


def count_rows(session: Session, table: str) -> int:
    return session.execute(select(func.count()).select_from(text(table))).scalar_one()


def unit_vector(dimensions: int, hot: int) -> list[float]:
    vector = [0.0] * dimensions
    vector[hot % dimensions] = 1.0
    return vector
