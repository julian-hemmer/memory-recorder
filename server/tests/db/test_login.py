from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from recorder.api.main import create_app
from recorder.cli import main
from recorder.config import get_settings
from recorder.db.models import WebSession

from .login import HASH, PASSWORD, log_in, make_client, make_settings


@pytest.fixture
def client(database_url: URL) -> Iterator[TestClient]:
    with make_client(database_url) as client:
        yield client


def open_sessions(session: Session) -> list[WebSession]:
    session.expire_all()
    return list(session.scalars(select(WebSession)))


def test_a_wrong_password_opens_nothing(client: TestClient, session: Session) -> None:
    response = client.post("/login", content="password=nope")
    assert response.status_code == 401
    assert "session" not in client.cookies
    assert open_sessions(session) == []
    assert client.get("/").status_code == 303


def test_login_opens_a_session_with_a_strict_http_only_cookie(client: TestClient, session: Session) -> None:
    response = client.post("/login", content=f"password={PASSWORD}&next=/devices")
    assert response.status_code == 303
    assert response.headers["location"] == "/devices"
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert "secure" not in cookie  # plain HTTP: the browser would drop a Secure cookie
    (row,) = open_sessions(session)
    assert timedelta(days=29) < row.expires_at - datetime.now(UTC) <= timedelta(days=30)
    assert client.get("/devices").status_code == 200
    assert client.get("/login?next=/devices").headers["location"] == "/devices"  # already logged in
    assert client.get("/conversations/0").status_code == 422  # past the login, refused by the page's own validation


def test_logout_closes_the_session_on_the_server(client: TestClient, session: Session) -> None:
    log_in(client)
    stolen = client.cookies["session"]
    assert client.post("/logout").status_code == 303
    assert open_sessions(session) == []
    client.cookies.set("session", stolen)  # the browser may keep the cookie: the server no longer accepts it
    assert client.get("/devices").status_code == 303


def test_an_expired_session_is_refused(client: TestClient, session: Session) -> None:
    log_in(client)
    session.execute(update(WebSession).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    session.commit()
    assert client.get("/devices").status_code == 303


def test_expired_sessions_are_cleaned_up_at_the_next_login(client: TestClient, session: Session) -> None:
    log_in(client)
    session.execute(update(WebSession).values(expires_at=datetime.now(UTC) - timedelta(days=1)))
    session.commit()
    client.cookies.clear()
    log_in(client)
    assert len(open_sessions(session)) == 1


def test_a_new_password_ends_the_sessions_of_the_old_one(database_url: URL, client: TestClient) -> None:
    log_in(client)
    cookie = client.cookies["session"]
    settings = make_settings(database_url)
    settings.secrets.web_password_hash = HASH.replace("$m=8,", "$m=16,")  # any other hash: another password
    with TestClient(create_app(settings), follow_redirects=False) as changed:
        changed.cookies.set("session", cookie)
        assert changed.get("/devices").status_code == 303


def test_a_session_of_one_secret_does_not_open_with_another(database_url: URL, client: TestClient) -> None:
    log_in(client)
    cookie = client.cookies["session"]
    settings = make_settings(database_url)
    settings.secrets.session_secret = "another secret"
    with TestClient(create_app(settings), follow_redirects=False) as other:
        other.cookies.set("session", cookie)
        assert other.get("/devices").status_code == 303


def test_revoke_logs_everybody_out(
    database_url: URL,
    client: TestClient,
    session: Session,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_in(client)
    with TestClient(create_app(make_settings(database_url)), follow_redirects=False) as second:
        log_in(second)
        assert len(open_sessions(session)) == 2
        monkeypatch.setenv("DATABASE_URL", database_url.render_as_string(hide_password=False))
        get_settings.cache_clear()
        try:
            main(["sessions", "revoke"])
        finally:
            get_settings.cache_clear()
        assert "2 web sessions closed" in capsys.readouterr().out
        assert client.get("/devices").status_code == 303
        assert second.get("/devices").status_code == 303


def test_right_password_still_gets_in_after_wrong_ones(database_url: URL) -> None:
    web: dict[str, object] = {"free_login_attempts": 2, "max_login_delay_s": 0.1, "max_login_wait_s": 5}
    with make_client(database_url, web) as client:
        for _ in range(4):
            assert client.post("/login", content="password=nope").status_code == 401
        assert client.post("/login", content=f"password={PASSWORD}").status_code == 303


def test_attempts_waiting_too_long_are_refused(database_url: URL) -> None:
    web: dict[str, object] = {"free_login_attempts": 1, "max_login_delay_s": 30, "max_login_wait_s": 0}
    with make_client(database_url, web) as client:
        assert client.post("/login", content="password=nope").status_code == 401  # free
        assert client.post("/login", content="password=nope").status_code == 401  # free, but the next one must wait
        response = client.post("/login", content="password=nope")
        assert response.status_code == 429
        assert response.headers["retry-after"] == "0"


@pytest.mark.parametrize(
    ("setting", "scheme", "secure"),
    [("auto", "http", False), ("auto", "https", True), ("always", "http", True), ("never", "https", False)],
)
def test_the_secure_flag_follows_the_setting(database_url: URL, setting: str, scheme: str, secure: bool) -> None:
    app = create_app(make_settings(database_url, {"cookie_secure": setting}))
    with TestClient(app, base_url=f"{scheme}://testserver", follow_redirects=False) as client:
        response = client.post("/login", content=f"password={PASSWORD}")
        assert ("secure" in response.headers["set-cookie"].lower()) is secure


def test_a_forwarded_proto_header_does_not_make_the_cookie_secure(client: TestClient) -> None:
    response = client.post("/login", content=f"password={PASSWORD}", headers={"x-forwarded-proto": "https"})
    assert "secure" not in response.headers["set-cookie"].lower()
