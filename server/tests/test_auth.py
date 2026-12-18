"""Login pieces that need no database: the signed cookie, the limiter, redirects, and the gate for visitors."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from recorder.api.auth import LoginLimiter, SessionSigner, safe_next
from recorder.api.main import create_app
from recorder.config import WebCfg, load_settings

CONFIG = Path(__file__).resolve().parents[1] / "config"


def anonymous_client(**environ: str) -> TestClient:
    """No cookie, so the gate answers without looking at the database."""
    app = create_app(load_settings(environ={"SESSION_SECRET": "test-secret", **environ}, cfg_dir=CONFIG))
    return TestClient(app, follow_redirects=False)


def test_pages_need_a_session() -> None:
    client = anonymous_client()
    response = client.get("/")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert client.get("/conversations/1").headers["location"] == "/login?next=%2Fconversations%2F1"
    assert client.get("/devices").headers["location"] == "/login?next=%2Fdevices"
    assert "no-store" in response.headers["cache-control"]


def test_public_paths_stay_open() -> None:
    client = anonymous_client()
    assert client.get("/healthz").status_code == 200
    assert client.get("/static/app.css").status_code == 200
    assert client.get("/login").status_code == 200
    # /ingest answers with its own relay-token check, not with a redirect to the login page
    assert client.post("/ingest").status_code == 401


def test_a_forged_cookie_is_refused_without_a_database() -> None:
    client = anonymous_client()
    for forged in (
        "v2.abc.9999999999.deadbeef",
        "v1.9999999999.deadbeef",
        "junk",
        SessionSigner(b"other", 60).issue("x"),
    ):
        client.cookies.set("session", forged)
        assert client.get("/").status_code == 303


def test_htmx_is_told_to_go_to_the_login_page() -> None:
    response = anonymous_client().get("/", headers={"HX-Request": "true"})
    assert response.status_code == 401
    assert response.headers["hx-redirect"] == "/login"


def test_without_a_configured_password_nobody_gets_in() -> None:
    client = anonymous_client()
    assert "WEB_PASSWORD_HASH" in client.get("/login").text
    assert client.post("/login", content="password=").status_code == 401
    assert client.get("/").status_code == 303


def test_a_huge_login_body_is_refused() -> None:
    assert anonymous_client().post("/login", content="password=" + "x" * 10_000).status_code == 413


@pytest.mark.parametrize("target", ["https://evil.example", "//evil.example", "/\\evil.example", "evil", ""])
def test_login_never_redirects_to_another_site(target: str) -> None:
    assert safe_next(target) == "/"


def test_login_returns_to_the_page_asked_for() -> None:
    assert safe_next("/conversations/3?x=1") == "/conversations/3?x=1"


def test_signer_expiry_and_tampering() -> None:
    signer = SessionSigner(b"s", 100)
    token = signer.issue("abc", now=1000)
    assert signer.read(token, now=1099) == "abc"
    assert signer.read(token, now=1100) is None
    assert signer.read(token.replace("abc", "abd"), now=1099) is None
    assert signer.read(None) is None
    assert signer.read("") is None
    assert signer.read("v3.abc.5.x") is None
    assert SessionSigner(b"another", 100).read(token, now=1099) is None


def limiter(**settings: float) -> LoginLimiter:
    return LoginLimiter(WebCfg(free_login_attempts=2, login_window_s=100, **settings))


def test_the_first_attempts_are_free_then_each_one_waits_longer() -> None:
    attempts = limiter()
    waits = [attempts.reserve("a", now=0) for _ in range(6)]
    # attempts 1 and 2 are free; the 3rd adds 1 s, the 4th 2 s, then 4 s, 8 s: each one waits for the previous ones
    assert waits == [0, 0, 0, 1, 3, 7]


def test_many_attempts_at_once_are_served_one_after_the_other() -> None:
    attempts = limiter(max_login_delay_s=30, max_login_wait_s=60)
    waits = [attempts.reserve("a", now=0) for _ in range(12)]
    assert waits[:6] == [0, 0, 0, 1, 3, 7]
    assert waits[6] == 15
    assert waits[7] == 15 + 16
    assert None in waits  # past 60 s of waiting: refused, so the queue cannot grow without end
    assert attempts.reserve("b", now=0) == 0  # another address is not affected


def test_the_delay_is_capped_and_forgotten_with_time() -> None:
    attempts = limiter(max_login_delay_s=2, max_login_wait_s=1000)
    waits = [attempts.reserve("a", now=0) for _ in range(6)]
    assert waits == [0, 0, 0, 1, 3, 5]
    assert attempts.reserve("a", now=10_000) == 0  # long after: back to free attempts


def test_a_right_password_clears_the_address() -> None:
    attempts = limiter()
    for _ in range(5):
        attempts.reserve("a", now=0)
    attempts.succeeded("a")
    assert attempts.reserve("a", now=1) == 0


def test_idle_addresses_are_dropped_when_there_are_too_many(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("recorder.api.auth.MAX_TRACKED_CLIENTS", 3)
    attempts = limiter()
    for number in range(3):
        attempts.reserve(f"old-{number}", now=0)
    attempts.reserve("new", now=1000)
    assert set(attempts.clients) == {"new"}
