"""Names from what people say: "Salut Marc", "je te présente Julie", "moi c'est Karim" (#25).

Once a conversation is over, the language model reads it and points at the lines where someone is called, introduced or
introduces themselves, with the name. This code checks the name is in that line, then gives the cue to a voice: the
speaker for "moi c'est Karim", otherwise the next other voice that speaks, within a few seconds. The model never sees a
voice's name nor decides who it goes to: that stays here, and is tested.

Cues pile up per voice (`name_evidence`). A name is suggested from `speakers.name_min_evidence` cues, and only applied
when the user confirms it on the voice's page; a refused name (`voices.rejected_names`) is not suggested again.
"""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import delete, exists, func, select
from sqlalchemy.orm import Session, sessionmaker

from ..config import ConversationCfg, SpeakersCfg
from ..db.models import NameCue, NameEvidence, Segment, Utterance, Voice, Window
from ..db.models.pipeline import WINDOW_QUEUE_STATUSES
from .llm import LlmAnswerError, LlmError
from .voices import VoiceError, lock

log = logging.getLogger(__name__)

LINES_PER_PART = 150  # about 4,000 tokens of French: a part fits in `llm.context_tokens`
OVERLAP = 10  # lines read twice, so that a cue at the edge of a part keeps its answer
ANSWER_LINES = 3  # the person called answers within this many lines…
ANSWER_WITHIN = timedelta(seconds=20)  # …and seconds
MAX_NAME = 40
NAME = re.compile(r"[^\W\d_]+(?:[-' ][^\W\d_]+){0,2}")
NOT_NAMES = {"monsieur", "madame", "mademoiselle", "toi", "moi", "vous", "tout le monde", "les gars", "mec"}

SYSTEM = """Tu lis la transcription automatique d'une conversation en français. Chaque ligne commence par son numéro,
puis par la personne qui parle entre crochets ([A], [B]… ; [?] si on ne sait pas).

Relève chaque endroit où le prénom ou le surnom d'une personne PRÉSENTE est prononcé :
- "addressed" : on parle à quelqu'un en l'appelant par son nom (« Salut Marc », « Tu viens, Julie ? ») ;
- "introduced" : on présente quelqu'un qui est là (« Je te présente Julie », « Voici mon frère Karim ») ;
- "self_introduced" : quelqu'un dit son propre nom (« Moi c'est Karim », « Je m'appelle Léa »).

Ne relève PAS une personne dont on parle sans qu'elle soit là (« Marc m'a appelé hier », « tu as vu Julie ? »), ni les
lieux, marques, personnages, ni « monsieur », « madame », « les gars ». Donne le numéro de la ligne où le nom est dit et
le nom tel qu'il y est écrit. S'il n'y en a aucun, renvoie une liste vide."""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "cues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "line": {"type": "integer"},
                    "name": {"type": "string"},
                    "cue": {"type": "string", "enum": [cue.value for cue in NameCue]},
                },
                "required": ["line", "name", "cue"],
            },
        }
    },
    "required": ["cues"],
}


class Llm(Protocol):
    def chat_json(self, system: str, user: str, schema: dict[str, Any]) -> Any: ...


@dataclass(frozen=True)
class Line:
    utterance_id: int
    voice_id: int | None
    starts_at: datetime
    ends_at: datetime
    text: str


@dataclass(frozen=True)
class Cue:
    line: int  # index in the conversation's lines
    name: str
    cue: NameCue


@dataclass(frozen=True)
class Found:
    voice_id: int
    utterance_id: int
    name: str
    cue: NameCue


def fold(text: str) -> str:
    """Case and accents do not count: "Élodie", "elodie" and "ELODIE" are the same name."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return " ".join("".join(char for char in decomposed if not unicodedata.combining(char)).split())


def clean_name(raw: str) -> str | None:
    """A first name or nickname of one to three words, capitalised if Whisper wrote it in lower case."""
    name = " ".join(raw.strip(' \t\n.,;:!?«»"').split())
    if not name or len(name) > MAX_NAME or NAME.fullmatch(name) is None or fold(name) in NOT_NAMES:
        return None
    return name if any(char.isupper() for char in name) else name.title()


def says(text: str, name: str) -> bool:
    """Whether the line contains the name, as whole words: the model must not make one up."""
    return re.search(rf"(?<!\w){re.escape(fold(name))}(?!\w)", fold(text)) is not None


def transcript(lines: Sequence[Line], part: range) -> str:
    letters: dict[int, str] = {}
    for line in lines:  # letters by order of first speech in the whole conversation, the same in every part
        if line.voice_id is not None and line.voice_id not in letters:
            letters[line.voice_id] = letter(len(letters))
    return "\n".join(
        f"{index + 1} [{letters.get(lines[index].voice_id or 0, '?')}] {lines[index].text}" for index in part
    )


def letter(number: int) -> str:
    return chr(ord("A") + number) if number < 26 else f"A{number}"


def parts(count: int, size: int = LINES_PER_PART, overlap: int = OVERLAP) -> list[range]:
    if count <= size:
        return [range(count)]
    starts = range(0, count - overlap, size - overlap)
    return [range(start, min(start + size, count)) for start in starts]


def parse(answer: Any, lines: Sequence[Line], part: range) -> list[Cue]:
    """The cues of a model's answer that hold: a line of this part, a known kind of cue, a name said in that line."""
    if not isinstance(answer, dict) or not isinstance(answer.get("cues"), list):
        raise LlmAnswerError(f"no list of cues in {str(answer)[:200]}")
    cues = []
    for item in answer["cues"]:
        if not isinstance(item, dict):
            continue
        line, raw, kind = item.get("line"), item.get("name"), item.get("cue")
        if not isinstance(line, int) or line - 1 not in part or not isinstance(raw, str):
            continue
        if kind not in {cue.value for cue in NameCue}:
            continue
        name = clean_name(raw)
        if name is None or not says(lines[line - 1].text, name):
            continue
        cues.append(Cue(line - 1, name, NameCue(kind)))
    return cues


def attribute(lines: Sequence[Line], cue: Cue) -> Found | None:
    """The voice the name belongs to, or None when it cannot be told."""
    said = lines[cue.line]
    if cue.cue is NameCue.SELF_INTRODUCED:
        target = said.voice_id
    else:
        if said.voice_id is None:  # an unknown speaker may be the one who answers
            return None
        target = None
        for answer in lines[cue.line + 1 : cue.line + 1 + ANSWER_LINES]:
            if answer.starts_at - said.ends_at > ANSWER_WITHIN:
                break
            if answer.voice_id != said.voice_id:
                target = answer.voice_id  # None: someone unknown answered
                break
    return Found(target, said.utterance_id, cue.name, cue.cue) if target is not None else None


def find_names(lines: Sequence[Line], llm: Llm) -> list[Found]:
    found: dict[tuple[int, str], Found] = {}  # the overlap of two parts gives the same cue twice
    for part in parts(len(lines)):
        answer = llm.chat_json(SYSTEM, transcript(lines, part), SCHEMA)
        for cue in parse(answer, lines, part):
            evidence = attribute(lines, cue)
            if evidence is not None:
                found.setdefault((evidence.utterance_id, fold(evidence.name)), evidence)
    return [evidence for evidence in found.values() if not calls_someone(lines, evidence, found)]


def calls_someone(lines: Sequence[Line], evidence: Found, found: dict[tuple[int, str], Found]) -> bool:
    """Whether the voice says this name to or about someone else in the conversation: then it is not theirs.

    Catches the model's mistakes, such as "Julie, tu me passes le sel ?" answered by the one who said it.
    """
    for line in lines:
        if line.voice_id != evidence.voice_id or not says(line.text, evidence.name):
            continue
        own = found.get((line.utterance_id, fold(evidence.name)))
        if own is None or own.cue is not NameCue.SELF_INTRODUCED:
            return True
    return False


class NamesStage:
    """Reads one finished conversation for names; the most recent first, and only when no audio waits."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        llm: Llm,
        conversation: ConversationCfg,
        retry_s: float,
        clock: Any = time.monotonic,
    ) -> None:
        self.sessions = sessions
        self.llm = llm
        self.over_after = timedelta(seconds=conversation.gap_s)  # no more speech can join it, unless late audio
        self.retry_s = retry_s
        self.clock = clock
        self.paused_until = 0.0

    def step(self) -> bool:
        if self.clock() < self.paused_until:
            return False
        with self.sessions() as session:
            if session.scalar(select(exists().where(Window.status.in_(WINDOW_QUEUE_STATUSES)))):
                return False  # transcription first: the spool is in memory
            segment_id = session.scalar(
                select(Segment.id)
                .where(Segment.names_checked_at.is_(None), Segment.ends_at < func.now() - self.over_after)
                .order_by(Segment.ends_at.desc())
                .limit(1)
            )
            if segment_id is None:
                return False
            lines = self._lines(session, segment_id)
        found: list[Found] = []
        if any(line.voice_id is not None for line in lines):
            try:
                found = find_names(lines, self.llm)
            except LlmAnswerError as error:  # the same answer would come again: skip this conversation
                log.warning("conversation %d: names not read: %s", segment_id, error)
            except LlmError as error:
                log.warning("names: %s; next try in %.0f s", error, self.retry_s)
                self.paused_until = self.clock() + self.retry_s
                return False
        self._store(segment_id, lines, found)
        return True

    def _lines(self, session: Session, segment_id: int) -> list[Line]:
        rows = session.execute(
            select(Utterance.id, Utterance.voice_id, Utterance.starts_at, Utterance.ends_at, Utterance.text)
            .where(Utterance.segment_id == segment_id)
            .order_by(Utterance.starts_at, Utterance.id)
        )
        return [Line(*row) for row in rows]

    def _store(self, segment_id: int, lines: list[Line], found: list[Found]) -> None:
        with self.sessions.begin() as session:
            lock(session)  # voices are not merged or deleted meanwhile
            segment = session.get(Segment, segment_id, with_for_update=True)
            if segment is None or segment.names_checked_at is not None:
                return  # deleted, or read by another worker
            if [line.utterance_id for line in self._lines(session, segment_id)] != [
                line.utterance_id for line in lines
            ]:
                return  # it grew while the model read it: it will be read again
            voices = set(session.scalars(select(Voice.id).where(Voice.id.in_({item.voice_id for item in found}))))
            session.execute(delete(NameEvidence).where(NameEvidence.segment_id == segment_id))
            session.add_all(
                NameEvidence(
                    voice_id=item.voice_id,
                    segment_id=segment_id,
                    utterance_id=item.utterance_id,
                    name=item.name,
                    cue=item.cue.value,
                )
                for item in found
                if item.voice_id in voices
            )
            segment.names_checked_at = session.execute(select(func.now())).scalar_one()
        names = ", ".join(sorted({item.name for item in found})) or "none"
        log.info("conversation %d read for names (%d lines): %s", segment_id, len(lines), names)


@dataclass(frozen=True)
class Suggestion:
    name: str
    count: int  # cues for this name
    utterance_ids: list[int]  # where it was said, most recent last


def suggestions(session: Session, cfg: SpeakersCfg, voice_ids: Iterable[int] | None = None) -> dict[int, Suggestion]:
    """The name to suggest for each voice: the one with the most cues, if it has enough and was neither given nor
    refused."""
    query = (
        select(NameEvidence.voice_id, NameEvidence.name, NameEvidence.utterance_id, Voice.name, Voice.rejected_names)
        .join(Voice, Voice.id == NameEvidence.voice_id)
        .order_by(NameEvidence.voice_id, NameEvidence.id)
    )
    if voice_ids is not None:
        query = query.where(NameEvidence.voice_id.in_(list(voice_ids)))
    cues: dict[int, dict[str, list[tuple[str, int | None]]]] = {}
    current: dict[int, tuple[str | None, list[str]]] = {}
    for voice_id, name, utterance_id, given, rejected in session.execute(query):
        cues.setdefault(voice_id, {}).setdefault(fold(name), []).append((name, utterance_id))
        current[voice_id] = (given, rejected)
    found = {}
    for voice_id, names in cues.items():
        given, rejected = current[voice_id]
        skip = {fold(name) for name in rejected} | ({fold(given)} if given else set())
        candidates = [(len(items), key) for key, items in names.items() if key not in skip]
        if not candidates:
            continue
        count, key = max(candidates)
        if count < cfg.name_min_evidence:
            continue
        spelling = Counter(name for name, _ in names[key]).most_common(1)[0][0]
        found[voice_id] = Suggestion(spelling, count, [item for _, item in names[key] if item is not None])
    return found


def reject_name(session: Session, voice_id: int, refused: str) -> None:
    """A suggested name that is wrong for this voice: it is not suggested again. Its cues stay."""
    voice = session.get(Voice, voice_id, with_for_update=True)
    if voice is None:
        raise VoiceError(f"there is no voice #{voice_id}")
    key = fold(refused)
    if key and key not in voice.rejected_names:
        voice.rejected_names = [*voice.rejected_names, key]
