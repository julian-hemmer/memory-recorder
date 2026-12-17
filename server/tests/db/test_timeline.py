from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from recorder.api.auth import SessionSigner
from recorder.api.main import create_app
from recorder.api.timeline import french_date, french_duration
from recorder.config import Settings
from recorder.db.models import Recording, Segment, Utterance

from .factories import make_device, make_recording, make_window

PARIS = ZoneInfo("Europe/Paris")
REFRESH = 'hx-trigger="every 60s"'
SESSION_SECRET = "test-secret"


@pytest.fixture
def client(database_url: URL) -> Iterator[TestClient]:
    url = database_url.render_as_string(hide_password=False)
    secrets = {"database_url": url, "session_secret": SESSION_SECRET}
    with TestClient(create_app(Settings.model_validate({"secrets": secrets}))) as client:
        client.cookies.set("session", SessionSigner(SESSION_SECRET.encode(), 3600).issue())  # logged in
        yield client


@pytest.fixture
def recording(session: Session) -> Recording:
    return make_recording(session, make_device(session))


def talk(session: Session, recording: Recording, start: datetime, *texts: str, minutes: int = 5) -> int:
    """A conversation with one utterance every 10 seconds, stored last one first."""
    segment = Segment(recording_id=recording.id, starts_at=start, ends_at=start + timedelta(minutes=minutes))
    session.add(segment)
    session.flush()
    window = make_window(session, recording, first_seq=segment.id * 100)
    for index, text in reversed(list(enumerate(texts))):
        said_at = start + timedelta(seconds=10 * index)
        session.add(
            Utterance(
                window_id=window.id,
                segment_id=segment.id,
                starts_at=said_at,
                ends_at=said_at + timedelta(seconds=3),
                text=text,
            )
        )
        session.flush()
    session.commit()
    return segment.id


def test_a_day_lists_its_conversations_in_order(client: TestClient, session: Session, recording: Recording) -> None:
    later = talk(session, recording, datetime(2026, 12, 14, 15, 0, tzinfo=PARIS), "à demain")
    first = talk(session, recording, datetime(2026, 12, 14, 9, 30, tzinfo=PARIS), "bonjour Marc", "ça va ?")
    response = client.get("/?day=2026-12-14")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    page = response.text
    assert "Lundi 14 décembre 2026" in page
    assert "09:30 à 09:35" in page
    assert "bonjour Marc ça va ?" in page
    assert 0 < page.index(f'href="/conversations/{first}"') < page.index(f'href="/conversations/{later}"')
    assert REFRESH not in page


def test_a_conversation_belongs_to_the_local_day_it_started(
    client: TestClient, session: Session, recording: Recording
) -> None:
    talk(session, recording, datetime(2026, 12, 14, 23, 50, tzinfo=PARIS), "avant minuit", minutes=20)
    talk(session, recording, datetime(2026, 12, 15, 0, 30, tzinfo=PARIS), "après minuit")  # still the 14th in UTC
    recording_elsewhere = make_recording(session, recording.device, boot_id="00000002")
    recording_elsewhere.timezone = "Pacific/Kiritimati"  # UTC+14
    talk(session, recording_elsewhere, datetime(2026, 12, 14, 10, 15, tzinfo=UTC), "au bout du monde")

    the_14th, the_15th = client.get("/?day=2026-12-14").text, client.get("/?day=2026-12-15").text
    assert "avant minuit" in the_14th
    assert "23:50 à 00:10" in the_14th
    assert "après minuit" not in the_14th
    assert "au bout du monde" not in the_14th
    assert "avant minuit" not in the_15th
    assert "après minuit" in the_15th
    assert "au bout du monde" in the_15th
    assert "00:15 à 00:20" in the_15th


def test_links_skip_the_days_without_conversations(client: TestClient, session: Session, recording: Recording) -> None:
    for day in (1, 5, 10, 12):
        talk(session, recording, datetime(2026, 12, day, 12, 0, tzinfo=PARIS), "midi")
    page = client.get("/?day=2026-12-07").text
    assert "Aucune conversation" in page
    assert 'href="/?day=2026-12-05" rel="prev"' in page
    assert 'href="/?day=2026-12-10" rel="next"' in page
    assert 'rel="prev"' not in client.get("/?day=2026-12-01").text
    assert 'rel="next"' not in client.get("/?day=2026-12-12").text


@pytest.mark.parametrize("url", ["/", "/?day="])
def test_today_is_the_default_and_refreshes(
    client: TestClient, session: Session, recording: Recording, url: str
) -> None:
    conversation = talk(session, recording, datetime.now(UTC), "en ce moment")
    page = client.get(url).text
    assert "en ce moment" in page
    assert REFRESH in page
    assert REFRESH in client.get(f"/conversations/{conversation}").text


@pytest.mark.parametrize("day", ["hier", "2026-02-30", "0001-01-01", "9999-12-31"])
def test_a_bad_day_is_refused(client: TestClient, day: str) -> None:
    response = client.get("/", params={"day": day})
    assert response.status_code == 404
    assert "pas valide" in response.text


def test_a_transcript(client: TestClient, session: Session, recording: Recording) -> None:
    start = datetime(2026, 12, 14, 9, 30, tzinfo=PARIS)
    conversation = talk(session, recording, start, "bonjour", "<script>alert(1)</script>")
    talk(session, recording, start + timedelta(hours=1), "autre chose")
    response = client.get(f"/conversations/{conversation}")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    page = response.text
    assert page.index("bonjour") < page.index("&lt;script&gt;alert(1)")
    assert "<script>alert" not in page
    assert "09:30:10" in page
    assert page.count(">?</strong>") == 2
    assert 'href="/?day=2026-12-14"' in page
    assert "autre chose" not in page
    assert REFRESH not in page


def test_a_conversation_that_is_gone(client: TestClient) -> None:
    response = client.get("/conversations/12345")
    assert response.status_code == 404
    assert "existe plus" in response.text
    assert "<main" in response.text
    assert client.get(f"/conversations/{2**70}").status_code == 422


def test_french() -> None:
    assert french_date(date(2026, 8, 1)) == "samedi 1er août 2026"
    start = datetime(2026, 12, 14, 9, 0, tzinfo=PARIS)
    assert french_duration(start, start + timedelta(minutes=12, seconds=10)) == "12 min"
    assert french_duration(start, start + timedelta(seconds=20)) == "moins d'une minute"
