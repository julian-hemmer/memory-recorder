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
from .pipeline import names, voices

SAMPLES_IN_LIST = 3
SAMPLES_ON_PAGE = 10
QUOTES = 5  # lines where a suggested name was said, on the voice's page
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
class NameSuggestion:
    name: str
    cues: int
    quotes: list[Sample]  # where it was said, the most recent first; only on a voice's own page
    also_named: list[tuple[int, str]]  # (id, label) of other voices that already have this name


@dataclass(frozen=True)
class Person:
    id: int
    name: str | None
    is_owner: bool
    consent_given_at: datetime | None  # local time
    utterances: int
    last_heard: datetime | None  # local time
    samples: list[Sample]
    suggestion: NameSuggestion | None = None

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
            people = self._people(session, SAMPLES_IN_LIST, quotes=False)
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
            found = self._people(session, SAMPLES_ON_PAGE, True, Voice.id == voice_id)
        return found[0] if found else None

    def _people(self, session: Session, samples: int, quotes: bool, *where: ColumnElement[bool]) -> list[Person]:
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
        voice_ids = [row[0].id for row in rows]
        latest = self._samples(session, voice_ids, samples)
        suggested = self._suggestions(session, voice_ids, quotes)
        return [
            Person(
                id=voice.id,
                name=voice.name,
                is_owner=voice.is_owner,
                consent_given_at=self._local(voice.consent_given_at),
                utterances=count or 0,
                last_heard=self._local(last),
                samples=latest.get(voice.id, []),
                suggestion=suggested.get(voice.id),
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

    def _suggestions(self, session: Session, voice_ids: list[int], quotes: bool) -> dict[int, NameSuggestion]:
        found = names.suggestions(session, self.cfg, voice_ids)
        if not found:
            return {}
        named = session.execute(select(Voice.id, Voice.name, Voice.is_owner).where(Voice.name.is_not(None))).all()
        result = {}
        for voice_id, suggestion in found.items():
            key = names.fold(suggestion.name)
            also = [
                (other.id, french_label(other.id, other.name, other.is_owner))
                for other in named
                if other.id != voice_id and other.name and names.fold(other.name) == key
            ]
            said = self._quotes(session, suggestion.utterance_ids[-QUOTES:]) if quotes else []
            result[voice_id] = NameSuggestion(suggestion.name, suggestion.count, said, also)
        return result

    def _quotes(self, session: Session, utterance_ids: list[int]) -> list[Sample]:
        rows = session.execute(
            select(Utterance.starts_at, Utterance.text, Utterance.segment_id, Recording.timezone)
            .join(Segment, Segment.id == Utterance.segment_id)
            .join(Recording, Recording.id == Segment.recording_id)
            .where(Utterance.id.in_(utterance_ids))
            .order_by(Utterance.starts_at.desc())
        )
        return [Sample(row.starts_at.astimezone(ZoneInfo(row.timezone)), row.text, row.segment_id) for row in rows]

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

    def confirm_name(self, voice_id: int, name: str) -> bool:
        """Gives the voice the name suggested for it. False when that is no longer the suggestion."""
        with self.sessions.begin() as session:
            voices.lock(session)
            suggestion = names.suggestions(session, self.cfg, [voice_id]).get(voice_id)
            if suggestion is None or suggestion.name != name:
                if session.get(Voice, voice_id) is None:
                    raise voices.VoiceError(f"there is no voice #{voice_id}")
                return False
            voices.name(session, voice_id, name)
            return True

    def reject_name(self, voice_id: int, name: str) -> None:
        with self.sessions.begin() as session:
            names.reject_name(session, voice_id, name)

    def forget(self, voice_id: int) -> None:
        with self.sessions.begin() as session:
            voices.forget(session, voice_id)
