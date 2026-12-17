from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from recorder.api.auth import SessionSigner
from recorder.api.devices import french_ago, next_occurrence, volts
from recorder.api.main import create_app
from recorder.config import Settings
from recorder.db.models import Device

from .factories import make_device

SESSION_SECRET = "test-secret"
PARIS = ZoneInfo("Europe/Paris")


@pytest.fixture
def client(database_url: URL) -> Iterator[TestClient]:
    secrets = {"database_url": database_url.render_as_string(hide_password=False), "session_secret": SESSION_SECRET}
    app = create_app(Settings.model_validate({"secrets": secrets}))
    with TestClient(app, follow_redirects=False) as client:
        client.cookies.set("session", SessionSigner(SESSION_SECRET.encode(), 3600).issue())
        yield client


@pytest.fixture
def device(session: Session) -> Device:
    device = make_device(session)
    session.commit()
    return device


def reload(session: Session, device: Device) -> Device:
    session.expire_all()
    return session.get_one(Device, device.id)


def test_without_a_pin_the_page_says_so(client: TestClient) -> None:
    page = client.get("/devices")
    assert page.status_code == 200
    assert "Aucun boîtier" in page.text
    assert page.headers["cache-control"] == "no-store"


def test_the_page_shows_what_the_pin_reported(client: TestClient, session: Session, device: Device) -> None:
    device.last_seen_at = datetime.now(UTC) - timedelta(minutes=3)
    device.battery_mv = 3920
    device.buffer_ready = 4
    device.dropped_chunks = 2
    device.firmware_version = "0.3.1"
    session.commit()
    page = client.get("/devices").text
    assert "pin-a1b2c3" in page
    assert "il y a 3 min" in page
    assert "3,92 V" in page
    assert "4 morceaux en attente" in page
    assert "2 depuis le démarrage" in page
    assert "0.3.1" in page
    assert "enregistre" in page
    assert "faible" not in page


def test_a_pin_not_heard_for_a_while_is_out_of_reach(client: TestClient, session: Session, device: Device) -> None:
    device.last_seen_at = datetime.now(UTC) - timedelta(hours=2)
    device.battery_mv = 3300
    session.commit()
    page = client.get("/devices").text
    assert "hors de portée" in page
    assert "faible" in page


def test_a_pin_that_never_reported_shows_unknowns(client: TestClient, device: Device) -> None:
    page = client.get("/devices").text
    assert "jamais" in page
    assert "inconnue" in page
    assert "inconnu" in page


def test_mute_and_unmute(client: TestClient, session: Session, device: Device) -> None:
    response = client.post(f"/devices/{device.id}/mute", content="muted=1")
    assert response.status_code == 303
    assert response.headers["location"] == "/devices"
    assert reload(session, device).muted is True
    assert "en sourdine" in client.get("/devices").text
    client.post(f"/devices/{device.id}/mute", content="muted=0")
    assert reload(session, device).muted is False


@pytest.mark.parametrize("body", ["", "muted=yes", "muted=2"])
def test_mute_needs_a_clear_answer(client: TestClient, device: Device, body: str) -> None:
    assert client.post(f"/devices/{device.id}/mute", content=body).status_code == 400


def test_sleep_until_a_time_then_cancel(client: TestClient, session: Session, device: Device) -> None:
    response = client.post(f"/devices/{device.id}/sleep", content="until=07%3A30")
    assert response.status_code == 303
    until = reload(session, device).sleep_until
    assert until is not None
    local = until.astimezone(PARIS)
    assert (local.hour, local.minute) == (7, 30)
    assert timedelta(0) < until - datetime.now(UTC) <= timedelta(hours=25)
    assert "en veille" in client.get("/devices").text
    client.post(f"/devices/{device.id}/sleep", content="cancel=1")
    assert reload(session, device).sleep_until is None


@pytest.mark.parametrize("body", ["", "until=25:00", "until=7:30", "until=07:60", "until=abc"])
def test_sleep_needs_a_time(client: TestClient, session: Session, device: Device, body: str) -> None:
    assert client.post(f"/devices/{device.id}/sleep", content=body).status_code == 400
    assert reload(session, device).sleep_until is None


def test_an_unknown_device_is_a_404(client: TestClient) -> None:
    assert client.post("/devices/nobody/mute", content="muted=1").status_code == 404
    assert client.post("/devices/nobody/sleep", content="cancel=1").status_code == 404
    assert client.post("/devices/bad%20id/mute", content="muted=1").status_code == 422


def test_the_page_and_its_forms_need_the_login(client: TestClient, device: Device) -> None:
    client.cookies.clear()
    assert client.get("/devices").status_code == 303
    assert client.post(f"/devices/{device.id}/mute", content="muted=1").status_code == 303


def test_next_occurrence_is_today_or_tomorrow() -> None:
    now = datetime(2026, 12, 17, 10, 0, tzinfo=PARIS)
    assert next_occurrence("11:30", now) == datetime(2026, 12, 17, 11, 30, tzinfo=PARIS)
    assert next_occurrence("09:15", now) == datetime(2026, 12, 18, 9, 15, tzinfo=PARIS)
    assert next_occurrence("10:00", now) == datetime(2026, 12, 18, 10, 0, tzinfo=PARIS)
    assert next_occurrence("24:00", now) is None


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (5, "à l'instant"),
        (60, "il y a 1 min"),
        (3599, "il y a 59 min"),
        (7200, "il y a 2 h"),
        (3 * 86400, "il y a 3 jours"),
    ],
)
def test_french_ago(seconds: int, text: str) -> None:
    assert french_ago(seconds) == text


def test_volts() -> None:
    assert volts(4100) == "4,10 V"
    assert volts(0) == volts(None) == "inconnue"
