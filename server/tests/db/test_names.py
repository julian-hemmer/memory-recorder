from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.engine import URL, Engine
from sqlalchemy.orm import Session, sessionmaker

from recorder.config import ConversationCfg, SpeakersCfg
from recorder.db import create_session_factory
from recorder.db.models import NameEvidence, Recording, Segment, Utterance, Voice, Window
from recorder.pipeline.conversations import ConversationStage
from recorder.pipeline.llm import LlmAnswerError, LlmError
from recorder.pipeline.names import NamesStage, reject_name, suggestions
from recorder.pipeline.voices import merge

from .factories import count_rows, make_device, make_recording, make_segment, make_utterance, make_voice, make_window
from .login import log_in, make_client

CFG = SpeakersCfg()


class Llm:
    """Calls whoever is named in the line "Salut <name>"; or fails as told."""

    def __init__(self) -> None:
        self.calls = 0
        self.error: Exception | None = None

    def chat_json(self, system: str, user: str, schema: dict[str, Any]) -> Any:
        self.calls += 1
        if self.error is not None:
            raise self.error
        cues = []
        for line in user.splitlines():
            number, _, text = line.split(" ", 2)
            if text.startswith("Salut "):
                cues.append({"line": int(number), "name": text.removeprefix("Salut ").rstrip(" !"), "cue": "addressed"})
        return {"cues": cues}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def sessions(engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(engine)


@pytest.fixture
def recording(session: Session) -> Recording:
    return make_recording(session, make_device(session))


@pytest.fixture
def window(session: Session, recording: Recording) -> Window:
    return make_window(session, recording, status="done")


def stage(sessions: sessionmaker[Session], llm: Llm, clock: Clock | None = None) -> NamesStage:
    return NamesStage(sessions, llm, ConversationCfg(), retry_s=300, clock=clock or Clock())


def talk(session: Session, window: Window, start: float, *lines: tuple[Voice | None, str]) -> Segment:
    segment = make_segment(session, window.recording, start, start + 4 * len(lines))
    for index, (voice, text) in enumerate(lines):
        make_utterance(session, window, segment, voice, text, start + 4 * index)
    session.commit()
    return segment


def greet(session: Session, window: Window, start: float, caller: Voice, called: Voice, name: str) -> Segment:
    return talk(session, window, start, (caller, f"Salut {name} !"), (called, "Salut !"))


def evidence(session: Session) -> list[tuple[int, str, str]]:
    session.expire_all()
    return [
        (row.voice_id, row.name, row.cue)
        for row in session.scalars(select(NameEvidence).order_by(NameEvidence.segment_id, NameEvidence.id))
    ]


def test_a_finished_conversation_is_read_once(
    session: Session, sessions: sessionmaker[Session], window: Window
) -> None:
    me, marc = make_voice(session, is_owner=True), make_voice(session)
    segment = greet(session, window, 0, me, marc, "Marc")
    llm = Llm()
    names = stage(sessions, llm)
    assert names.step()
    assert evidence(session) == [(marc.id, "Marc", "addressed")]
    session.refresh(segment)
    assert segment.names_checked_at is not None
    assert not names.step()
    assert llm.calls == 1


def test_not_while_it_may_go_on_nor_while_audio_waits(
    session: Session, sessions: sessionmaker[Session], recording: Recording, window: Window
) -> None:
    me, marc = make_voice(session, is_owner=True), make_voice(session)
    segment = greet(session, window, 0, me, marc, "Marc")
    now = session.execute(select(Segment.ends_at).where(Segment.id == segment.id)).scalar_one()
    session.execute(update(Segment).values(ends_at=datetime.now(now.tzinfo) - timedelta(seconds=60)))
    session.commit()
    llm = Llm()
    assert not stage(sessions, llm).step()  # a silence of 2 minutes ends a conversation
    session.execute(update(Segment).values(ends_at=now))
    make_window(session, recording, first_seq=100)  # pending
    session.commit()
    assert not stage(sessions, llm).step()
    assert llm.calls == 0


def test_the_most_recent_first_and_without_voices_no_llm(
    session: Session, sessions: sessionmaker[Session], window: Window
) -> None:
    me, marc, julie = make_voice(session, is_owner=True), make_voice(session), make_voice(session)
    older = greet(session, window, 0, me, marc, "Marc")
    newer = greet(session, window, 1000, me, julie, "Julie")
    silent = talk(session, window, 2000, (None, "Salut Paul !"), (None, "Salut !"))
    llm = Llm()
    names = stage(sessions, llm)
    assert [names.step() for _ in range(4)] == [True, True, True, False]
    assert llm.calls == 2  # not for the conversation without a recognised voice
    assert [row[1] for row in evidence(session)] == ["Marc", "Julie"]
    session.expire_all()
    order = session.scalars(select(Segment.id).order_by(Segment.names_checked_at)).all()
    assert order == [silent.id, newer.id, older.id]


def test_a_conversation_that_grows_is_read_again(
    session: Session, sessions: sessionmaker[Session], recording: Recording, window: Window
) -> None:
    me, marc = make_voice(session, is_owner=True), make_voice(session)
    segment = greet(session, window, 0, me, marc, "Marc")
    names = stage(sessions, Llm())
    names.step()
    late = make_window(session, recording, first_seq=50, status="done")
    make_utterance(session, late, None, me, "Salut Marco !", 10)
    make_utterance(session, late, None, marc, "Arrête !", 14)
    session.commit()
    assert ConversationStage(sessions, ConversationCfg()).step()
    session.refresh(segment)
    assert segment.names_checked_at is None
    assert names.step()
    assert evidence(session) == [(marc.id, "Marc", "addressed"), (marc.id, "Marco", "addressed")]  # not twice Marc


def test_one_that_changes_while_read_is_left_for_later(
    session: Session, sessions: sessionmaker[Session], window: Window
) -> None:
    me, marc = make_voice(session, is_owner=True), make_voice(session)
    segment = greet(session, window, 0, me, marc, "Marc")

    class Meanwhile(Llm):
        def chat_json(self, system: str, user: str, schema: dict[str, Any]) -> Any:
            make_utterance(session, window, segment, marc, "et moi aussi", 8)
            session.commit()
            return super().chat_json(system, user, schema)

    assert stage(sessions, Meanwhile()).step()
    assert evidence(session) == []
    session.refresh(segment)
    assert segment.names_checked_at is None


def test_ollama_down_waits_then_tries_again(session: Session, sessions: sessionmaker[Session], window: Window) -> None:
    me, marc = make_voice(session, is_owner=True), make_voice(session)
    greet(session, window, 0, me, marc, "Marc")
    llm, clock = Llm(), Clock()
    names = stage(sessions, llm, clock)
    llm.error = LlmError("connection refused")
    assert not names.step()
    llm.error = None
    clock.now += 299
    assert not names.step()
    assert llm.calls == 1
    clock.now += 2
    assert names.step()
    assert len(evidence(session)) == 1


def test_a_wrong_answer_skips_the_conversation(
    session: Session, sessions: sessionmaker[Session], window: Window
) -> None:
    me, marc = make_voice(session, is_owner=True), make_voice(session)
    segment = greet(session, window, 0, me, marc, "Marc")
    llm = Llm()
    llm.error = LlmAnswerError("not json")
    assert stage(sessions, llm).step()
    session.refresh(segment)
    assert segment.names_checked_at is not None
    assert evidence(session) == []


def test_a_suggestion_needs_enough_cues_and_is_never_applied(
    session: Session, sessions: sessionmaker[Session], window: Window
) -> None:
    me, marc = make_voice(session, is_owner=True), make_voice(session)
    names = stage(sessions, Llm())
    for start, name in ((0, "Marc"), (1000, "marc"), (2000, "Max")):
        greet(session, window, start, me, marc, name)
        names.step()
    assert suggestions(session, CFG) == {}
    greet(session, window, 3000, me, marc, "Marc")
    names.step()
    found = suggestions(session, CFG)
    assert list(found) == [marc.id]
    assert (found[marc.id].name, found[marc.id].count) == ("Marc", 3)
    assert len(found[marc.id].utterance_ids) == 3
    session.refresh(marc)
    assert marc.name is None


def test_a_given_or_refused_name_is_not_suggested(
    session: Session, sessions: sessionmaker[Session], window: Window
) -> None:
    me, marc = make_voice(session, is_owner=True), make_voice(session)
    names = stage(sessions, Llm())
    for start in (0, 1000, 2000):
        greet(session, window, start, me, marc, "Marc")
        names.step()
    reject_name(session, marc.id, "MARC")
    session.commit()
    assert suggestions(session, CFG) == {}
    session.execute(update(Voice).where(Voice.id == marc.id).values(rejected_names=[], name="Marc"))
    session.commit()
    assert suggestions(session, CFG) == {}


def test_merging_keeps_cues_and_refusals(session: Session, sessions: sessionmaker[Session], window: Window) -> None:
    me, marc, again = make_voice(session, is_owner=True), make_voice(session), make_voice(session)
    names = stage(sessions, Llm())
    for start, voice in ((0, marc), (1000, marc), (2000, again)):
        greet(session, window, start, me, voice, "Marc")
        names.step()
    reject_name(session, again.id, "Marco")
    session.commit()
    assert suggestions(session, CFG) == {}
    merge(session, marc.id, again.id, CFG)
    session.commit()
    assert suggestions(session, CFG)[marc.id].count == 3
    session.refresh(marc)
    assert marc.rejected_names == ["marco"]


def test_deleting_the_conversation_or_the_voice_deletes_its_cues(
    session: Session, sessions: sessionmaker[Session], window: Window
) -> None:
    me, marc, julie = make_voice(session, is_owner=True), make_voice(session), make_voice(session)
    first = greet(session, window, 0, me, marc, "Marc")
    greet(session, window, 1000, me, julie, "Julie")
    names = stage(sessions, Llm())
    names.step()
    names.step()
    session.delete(first)
    session.delete(julie)
    session.commit()
    assert count_rows(session, "name_evidence") == 0
    assert session.scalar(select(Utterance.id).where(Utterance.text == "Salut Julie !")) is not None


# -- the web pages and the command line -----------------------------------------------------------------------------


@pytest.fixture
def client(database_url: URL) -> Iterator[TestClient]:
    with make_client(database_url) as client:
        log_in(client)
        yield client


@pytest.fixture
def suggested(session: Session, sessions: sessionmaker[Session], window: Window) -> Voice:
    me, marc = make_voice(session, is_owner=True), make_voice(session)
    names = stage(sessions, Llm())
    for start in (0, 1000, 2000):
        greet(session, window, start, me, marc, "Marc")
        names.step()
    return marc


def test_the_pages_show_the_suggestion(client: TestClient, session: Session, suggested: Voice) -> None:
    assert "<mark>Marc ?</mark>" in client.get("/voices").text
    page = client.get(f"/voices/{suggested.id}").text
    assert "Est-ce <strong>Marc</strong> ?" in page
    assert "entendu 3 fois" in page
    assert page.count("« Salut Marc ! »") == 3
    assert "Oui, c'est Marc" in page
    other = make_voice(session, "Marc")
    session.commit()
    assert f'<a href="/voices/{other.id}">ouvrez-la</a>' in client.get(f"/voices/{suggested.id}").text


def test_yes_names_the_voice(client: TestClient, session: Session, suggested: Voice) -> None:
    response = client.post(f"/voices/{suggested.id}/suggestion", content="name=Marc&answer=yes")
    assert (response.status_code, response.headers["location"]) == (303, f"/voices/{suggested.id}")
    session.refresh(suggested)
    assert suggested.name == "Marc"
    assert "Est-ce" not in client.get(f"/voices/{suggested.id}").text


def test_no_refuses_it(client: TestClient, session: Session, suggested: Voice) -> None:
    assert client.post(f"/voices/{suggested.id}/suggestion", content="name=Marc&answer=no").status_code == 303
    session.refresh(suggested)
    assert (suggested.name, suggested.rejected_names) == (None, ["marc"])
    assert "<mark>" not in client.get("/voices").text


def test_an_old_suggestion_is_not_applied(client: TestClient, session: Session, suggested: Voice) -> None:
    assert client.post(f"/voices/{suggested.id}/suggestion", content="name=Max&answer=yes").status_code == 303
    session.refresh(suggested)
    assert suggested.name is None
    for body in ("name=Marc&answer=maybe", "answer=yes", "name=&answer=no"):
        assert client.post(f"/voices/{suggested.id}/suggestion", content=body).status_code == 400
    assert client.post("/voices/999/suggestion", content="name=Marc&answer=yes").status_code == 404
    assert client.post("/voices/999/suggestion", content="name=Marc&answer=no").status_code == 404
