from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from recorder.db.models import Utterance, Voice, VoiceEmbedding, Window
from recorder.people import french_label

from .factories import count_rows, make_device, make_recording, make_segment, make_utterance, make_voice, make_window
from .login import log_in, make_client


@pytest.fixture
def client(database_url: URL) -> Iterator[TestClient]:
    with make_client(database_url) as client:
        log_in(client)
        yield client


@pytest.fixture
def window(session: Session) -> Window:
    return make_window(session, make_recording(session, make_device(session)))


def say(session: Session, window: Window, voice: Voice | None, text: str, start: float) -> Utterance:
    segment = make_segment(session, window.recording, start, start + 60)
    return make_utterance(session, window, segment, voice, text, start)


def test_labels() -> None:
    assert french_label(None, None, False) == "?"
    assert french_label(3, None, False) == "Inconnu n°3"
    assert french_label(3, "Marc", False) == "Marc"
    assert french_label(3, None, True) == "Moi"
    assert french_label(3, "Julian", True) == "Moi (Julian)"


def test_the_list_puts_the_owner_then_names_first(client: TestClient, session: Session, window: Window) -> None:
    stranger, marc, me = make_voice(session), make_voice(session, "Marc"), make_voice(session, is_owner=True)
    for index in range(5):
        say(session, window, stranger, f"phrase {index} <b>", index * 100)
    say(session, window, marc, "salut", 0)
    session.commit()
    page = client.get("/voices")
    assert page.headers["cache-control"] == "no-store"
    text = page.text
    assert text.index(">Moi<") < text.index(">Marc<") < text.index(f">Inconnu n°{stranger.id}<")
    assert "5 phrases" in text
    assert "phrase 4 &lt;b&gt;" in text
    assert "phrase 1" not in text  # only the 3 latest
    assert f'href="/voices/{me.id}"' in text


def test_a_voice_page_with_its_lines_and_the_others(client: TestClient, session: Session, window: Window) -> None:
    marc, other = make_voice(session, "Marc"), make_voice(session)
    line = say(session, window, marc, "on se voit demain", 0)
    session.commit()
    page = client.get(f"/voices/{marc.id}").text
    assert f'href="/conversations/{line.segment_id}">on se voit demain' in page
    assert f'<option value="{other.id}">Inconnu n°{other.id} (0 phrases)' in page
    assert "14/12 10:00" in page  # Paris time
    assert client.get("/voices/999").status_code == 404
    assert client.get(f"/voices/{2**70}").status_code == 422


def test_name_then_remove_it(client: TestClient, session: Session) -> None:
    voice = make_voice(session)
    session.commit()
    response = client.post(f"/voices/{voice.id}/name", content="name=+Marc+")
    assert (response.status_code, response.headers["location"]) == (303, f"/voices/{voice.id}")
    session.refresh(voice)
    assert voice.name == "Marc"
    client.post(f"/voices/{voice.id}/name", content="name=")
    session.refresh(voice)
    assert voice.name is None
    assert client.post(f"/voices/{voice.id}/name", content="name=" + "x" * 101).status_code == 400
    assert client.post("/voices/999/name", content="name=Marc").status_code == 404


def test_consent_with_its_date(client: TestClient, session: Session) -> None:
    voice = make_voice(session)
    session.commit()
    client.post(f"/voices/{voice.id}/consent", content="given=1")
    session.refresh(voice)
    assert voice.consent_given_at is not None
    assert abs(voice.consent_given_at - datetime.now(UTC)) < timedelta(minutes=1)
    assert "Consentement donné le" in client.get(f"/voices/{voice.id}").text
    client.post(f"/voices/{voice.id}/consent", content="given=0")
    session.refresh(voice)
    assert voice.consent_given_at is None
    assert client.post(f"/voices/{voice.id}/consent", content="given=yes").status_code == 400


def test_merge(client: TestClient, session: Session, window: Window) -> None:
    marc, unknown = make_voice(session, "Marc"), make_voice(session)
    line = say(session, window, unknown, "c'est encore moi", 0)
    session.commit()
    response = client.post(f"/voices/{marc.id}/merge", content=f"other={unknown.id}")
    assert (response.status_code, response.headers["location"]) == (303, f"/voices/{marc.id}")
    session.expire_all()
    assert line.voice_id == marc.id
    assert session.scalars(select(Voice.id)).all() == [marc.id]
    for body, code in ((f"other={marc.id}", 400), ("other=abc", 400), ("", 400), ("other=999", 404)):
        assert client.post(f"/voices/{marc.id}/merge", content=body).status_code == code


def test_delete_keeps_the_lines(client: TestClient, session: Session, window: Window) -> None:
    voice = make_voice(session, "Marc")
    line = say(session, window, voice, "bonjour", 0)
    session.add(VoiceEmbedding(voice_id=voice.id, model="speaker", embedding=[1.0, 0.0]))
    session.commit()
    voice_id = voice.id
    response = client.post(f"/voices/{voice_id}/delete")
    assert (response.status_code, response.headers["location"]) == (303, "/voices")
    session.expire_all()
    assert count_rows(session, "voices") == count_rows(session, "voice_embeddings") == 0
    assert session.scalar(select(Utterance.voice_id).where(Utterance.id == line.id)) is None
    assert client.post(f"/voices/{voice_id}/delete").status_code == 404


def test_transcripts_show_who_speaks(client: TestClient, session: Session, window: Window) -> None:
    me, marc = make_voice(session, is_owner=True), make_voice(session, "Marc")
    segment = make_segment(session, window.recording, 0, 60)
    make_utterance(session, window, segment, me, "salut", 0)
    make_utterance(session, window, segment, marc, "ça va", 5)
    make_utterance(session, window, segment, None, "hein", 10)
    session.commit()
    page = client.get(f"/conversations/{segment.id}").text
    assert page.index(f'href="/voices/{me.id}"><strong>Moi</strong>') < page.index("salut")
    assert page.index(f'href="/voices/{marc.id}"><strong>Marc</strong>') < page.index("ça va")
    assert page.count(">?</strong>") == 1


def test_the_pages_need_the_login(client: TestClient, session: Session) -> None:
    voice = make_voice(session)
    session.commit()
    client.cookies.clear()
    assert client.get("/voices").status_code == 303
    assert client.post(f"/voices/{voice.id}/delete").status_code == 303
    assert session.get(Voice, voice.id) is not None


def test_the_nav_links_to_the_voices(client: TestClient) -> None:
    assert 'href="/voices">Voix' in client.get("/voices").text
