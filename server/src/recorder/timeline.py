"""What the web UI shows of a day: its conversations, then the transcript of one. The HTTP side is in api/timeline.py.

A conversation belongs to the day it started, in the timezone of its recording.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Date, cast, func, select
from sqlalchemy.orm import Session, sessionmaker

from .db.models import Recording, Segment, Utterance, Voice
from .people import french_label

PREVIEW_UTTERANCES = 5
MAX_UTC_OFFSET = timedelta(hours=14)


@dataclass(frozen=True)
class Conversation:
    id: int
    starts_at: datetime  # local time, like every datetime here
    ends_at: datetime
    preview: str = ""

    @property
    def day(self) -> date:
        return self.starts_at.date()


@dataclass(frozen=True)
class Line:
    starts_at: datetime
    text: str
    voice_id: int | None = None
    speaker: str = "?"


@dataclass(frozen=True)
class Day:
    day: date
    conversations: list[Conversation]
    previous: date | None  # the closest days that have conversations
    next: date | None


class Timeline:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def day(self, day: date) -> Day:
        local_day = cast(func.timezone(Recording.timezone, Segment.starts_at), Date)
        midnight = datetime.combine(day, time(), UTC)
        first_words = (
            select(Utterance.text)
            .where(Utterance.segment_id == Segment.id)
            .order_by(Utterance.starts_at, Utterance.id)
            .limit(PREVIEW_UTTERANCES)
            .correlate(Segment)
            .subquery()
        )
        preview = select(func.string_agg(first_words.c.text, " ")).scalar_subquery()
        conversations = (
            select(Segment.id, Segment.starts_at, Segment.ends_at, Recording.timezone, preview.label("preview"))
            .join(Segment.recording)
            .where(
                local_day == day,
                # Implied by the line above, but can use the index on starts_at.
                Segment.starts_at.between(midnight - MAX_UTC_OFFSET, midnight + timedelta(days=1) + MAX_UTC_OFFSET),
            )
            .order_by(Segment.starts_at, Segment.id)
        )
        with self.sessions() as session:
            return Day(
                day=day,
                conversations=[
                    Conversation(
                        id=row.id,
                        starts_at=row.starts_at.astimezone(ZoneInfo(row.timezone)),
                        ends_at=row.ends_at.astimezone(ZoneInfo(row.timezone)),
                        preview=row.preview or "",
                    )
                    for row in session.execute(conversations)
                ],
                previous=session.scalar(select(func.max(local_day)).join(Segment.recording).where(local_day < day)),
                next=session.scalar(select(func.min(local_day)).join(Segment.recording).where(local_day > day)),
            )

    def conversation(self, conversation_id: int) -> tuple[Conversation, list[Line]] | None:
        with self.sessions() as session:
            row = session.execute(
                select(Segment.starts_at, Segment.ends_at, Recording.timezone)
                .join(Segment.recording)
                .where(Segment.id == conversation_id)
            ).one_or_none()
            if row is None:
                return None
            utterances = session.execute(
                select(Utterance.starts_at, Utterance.text, Voice.id, Voice.name, Voice.is_owner)
                .outerjoin(Voice, Voice.id == Utterance.voice_id)
                .where(Utterance.segment_id == conversation_id)
                .order_by(Utterance.starts_at, Utterance.id)
            ).all()
        zone = ZoneInfo(row.timezone)
        conversation = Conversation(conversation_id, row.starts_at.astimezone(zone), row.ends_at.astimezone(zone))
        return conversation, [
            Line(
                item.starts_at.astimezone(zone),
                item.text,
                item.id,
                french_label(item.id, item.name, bool(item.is_owner)),
            )
            for item in utterances
        ]
