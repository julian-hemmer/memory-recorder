"""What the web UI shows of the voices, and what it can change. The HTTP side is in api/voices.py.

The rules (merging, the owner, deletion) are in pipeline/voices.py, shared with the `recorder voices` command.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session, sessionmaker

from .config import SpeakersCfg
from .db.models import Recording, Segment, Utterance, Voice
from .pipeline import voices

SAMPLES_IN_LIST = 3
SAMPLES_ON_PAGE = 10
MAX_NAME = 100


def french_label(voice_id: int | None, name: str | None, is_owner: bool) -> str:
    if voice_id is None:
        return "?"
    if is_owner:
        return f"Moi ({name})" if name else "Moi"
    return name or f"Inconnu n°{voice_id}"


@dataclass(frozen=True)
class Sample:
    said_at: datetime  # local time
    text: str
    conversation_id: int | None


@dataclass(frozen=True)
class Person:
    id: int
    name: str | None
    is_owner: bool
    consent_given_at: datetime | None  # local time
    utterances: int
    last_heard: datetime | None  # local time
    samples: list[Sample]

    @property
    def label(self) -> str:
        return french_label(self.id, self.name, self.is_owner)


class People:
    def __init__(self, sessions: sessionmaker[Session], cfg: SpeakersCfg, timezone: str) -> None:
        self.sessions = sessions
        self.cfg = cfg
        self.zone = ZoneInfo(timezone)

    def all(self) -> list[Person]:
        """The owner first, then the named voices, then the others; the most recently heard first."""
        with self.sessions() as session:
            people = self._people(session, SAMPLES_IN_LIST)
        return sorted(
            people,
            key=lambda person: (
                not person.is_owner,
                person.name is None,
                -(person.last_heard.timestamp() if person.last_heard else 0),
                person.id,
            ),
        )

    def one(self, voice_id: int) -> Person | None:
        with self.sessions() as session:
            found = self._people(session, SAMPLES_ON_PAGE, Voice.id == voice_id)
        return found[0] if found else None

    def _people(self, session: Session, samples: int, *where: ColumnElement[bool]) -> list[Person]:
        heard = (
            select(Utterance.voice_id, func.count().label("utterances"), func.max(Utterance.starts_at).label("last"))
            .where(Utterance.voice_id.is_not(None))
            .group_by(Utterance.voice_id)
            .subquery()
        )
        rows = session.execute(
            select(Voice, heard.c.utterances, heard.c.last)
            .outerjoin(heard, heard.c.voice_id == Voice.id)
            .where(*where)
            .order_by(Voice.id)
        ).all()
        latest = self._samples(session, [row[0].id for row in rows], samples)
        return [
            Person(
                id=voice.id,
                name=voice.name,
                is_owner=voice.is_owner,
                consent_given_at=self._local(voice.consent_given_at),
                utterances=count or 0,
                last_heard=self._local(last),
                samples=latest.get(voice.id, []),
            )
            for voice, count, last in rows
        ]

    def _samples(self, session: Session, voice_ids: list[int], limit: int) -> dict[int, list[Sample]]:
        """The latest utterances of each voice, in the time zone of their recording."""
        if not voice_ids:
            return {}
        rank = func.row_number().over(partition_by=Utterance.voice_id, order_by=Utterance.starts_at.desc())
        ranked = (
            select(Utterance.voice_id, Utterance.starts_at, Utterance.text, Utterance.segment_id, rank.label("rank"))
            .where(Utterance.voice_id.in_(voice_ids))
            .subquery()
        )
        rows = session.execute(
            select(ranked, Recording.timezone)
            .outerjoin(Segment, Segment.id == ranked.c.segment_id)
            .outerjoin(Recording, Recording.id == Segment.recording_id)
            .where(ranked.c.rank <= limit)
            .order_by(ranked.c.voice_id, ranked.c.starts_at.desc())
        ).all()
        found: dict[int, list[Sample]] = {}
        for row in rows:
            zone = ZoneInfo(row.timezone) if row.timezone else self.zone
            found.setdefault(row.voice_id, []).append(Sample(row.starts_at.astimezone(zone), row.text, row.segment_id))
        return found

    def _local(self, moment: datetime | None) -> datetime | None:
        return moment.astimezone(self.zone) if moment else None

    # -- changes: each raises voices.VoiceError when the voice is gone --------------------------------------------

    def rename(self, voice_id: int, name: str) -> None:
        """An empty name removes it."""
        with self.sessions.begin() as session:
            voices.name(session, voice_id, name.strip() or None)

    def set_consent(self, voice_id: int, given: bool) -> None:
        with self.sessions.begin() as session:
            now = session.execute(select(func.now())).scalar_one()
            voices.set_consent(session, voice_id, now if given else None)

    def merge(self, kept_id: int, other_id: int) -> None:
        with self.sessions.begin() as session:
            voices.merge(session, kept_id, other_id, self.cfg)

    def forget(self, voice_id: int) -> None:
        with self.sessions.begin() as session:
            voices.forget(session, voice_id)
