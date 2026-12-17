from pathlib import Path

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from httpx2 import Response

from recorder.api.auth import LoginLimiter, SessionSigner, safe_next
from recorder.api.main import create_app
from recorder.config import load_settings

CONFIG = Path(__file__).resolve().parents[1] / "config"
PASSWORD = "correct horse battery staple"
HASH = PasswordHasher().hash(PASSWORD)


def make_client(**environ: str) -> TestClient:
    env = {"WEB_PASSWORD_HASH": HASH, "SESSION_SECRET": "test-secret", **environ}
    app = create_app(load_settings(environ=env, cfg_dir=CONFIG))
    return TestClient(app, follow_redirects=False, base_url="http://testserver")


def log_in(client: TestClient, password: str = PASSWORD, next_path: str = "/") -> Response:
    return client.post("/login", content=f"password={password}&next={next_path}")


def test_pages_need_a_session() -> None:
    client = make_client()
    response = client.get("/")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert client.get("/conversations/1").headers["location"] == "/login?next=%2Fconversations%2F1"
    assert "no-store" in response.headers["cache-control"]


def test_public_paths_stay_open() -> None:
    client = make_client()
    assert client.get("/healthz").status_code == 200
    assert client.get("/static/app.css").status_code == 200
    assert client.get("/login").status_code == 200
    # /ingest answers with its own relay-token check, not with a redirect to the login page
    assert client.post("/ingest").status_code == 401


def test_a_wrong_password_is_refused() -> None:
    client = make_client()
    response = log_in(client, "nope")
    assert response.status_code == 401
    assert "session" not in client.cookies
    assert client.get("/").status_code == 303


def test_login_sets_a_strict_http_only_cookie_and_opens_the_pages() -> None:
    client = make_client()
    response = log_in(client)
    assert response.status_code == 303
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert "secure" not in cookie  # plain HTTP: the browser would drop a Secure cookie
    assert client.get("/login").status_code == 303  # already logged in
    assert client.get("/conversations/0").status_code == 422  # past the login, refused by the page's own validation


def test_the_cookie_is_secure_behind_https() -> None:
    client = make_client()
    response = client.post("/login", content=f"password={PASSWORD}", headers={"x-forwarded-proto": "https"})
    assert "secure" in response.headers["set-cookie"].lower()


def test_logout_ends_the_session() -> None:
    client = make_client()
    log_in(client)
    assert client.post("/logout").status_code == 303
    assert client.get("/").status_code == 303


def test_a_forged_or_expired_cookie_is_refused() -> None:
    client = make_client()
    client.cookies.set("session", "v1.9999999999.deadbeef")
    assert client.get("/").status_code == 303
    other = SessionSigner(b"another secret", 60).issue()
    client.cookies.set("session", other)
    assert client.get("/").status_code == 303


def test_a_session_does_not_survive_another_secret() -> None:
    first = make_client(SESSION_SECRET="one")
    log_in(first)
    second = make_client(SESSION_SECRET="two")
    second.cookies.set("session", first.cookies["session"])
    assert second.get("/").status_code == 303


def test_htmx_is_told_to_go_to_the_login_page() -> None:
    response = make_client().get("/", headers={"HX-Request": "true"})
    assert response.status_code == 401
    assert response.headers["hx-redirect"] == "/login"


def test_without_a_configured_password_nobody_gets_in() -> None:
    client = make_client(WEB_PASSWORD_HASH="")
    assert "WEB_PASSWORD_HASH" in client.get("/login").text
    assert log_in(client, "").status_code == 401
    assert client.get("/").status_code == 303


def test_a_malformed_hash_refuses_everybody() -> None:
    client = make_client(WEB_PASSWORD_HASH="not-a-hash")
    assert log_in(client).status_code == 401


def test_too_many_failures_block_the_client_even_with_the_right_password() -> None:
    client = make_client(RECORDER__WEB__MAX_LOGIN_FAILURES="2")
    assert log_in(client, "a").status_code == 401
    assert log_in(client, "b").status_code == 401
    assert log_in(client).status_code == 429


def test_a_huge_login_body_is_refused() -> None:
    client = make_client()
    assert client.post("/login", content="password=" + "x" * 10_000).status_code == 413


@pytest.mark.parametrize("target", ["https://evil.example", "//evil.example", "/\\evil.example", "evil", ""])
def test_login_never_redirects_to_another_site(target: str) -> None:
    assert safe_next(target) == "/"
    client = make_client()
    assert log_in(client, next_path=target).headers["location"] == "/"


def test_login_returns_to_the_page_asked_for() -> None:
    assert safe_next("/conversations/3?x=1") == "/conversations/3?x=1"


def test_signer_expiry() -> None:
    signer = SessionSigner(b"s", 100)
    token = signer.issue(now=1000)
    assert signer.valid(token, now=1099)
    assert not signer.valid(token, now=1100)
    assert not signer.valid(None)
    assert not signer.valid("")
    assert not signer.valid("v2.5.x")


def test_limiter_forgets_old_failures() -> None:
    limiter = LoginLimiter(limit=2, window_s=10)
    limiter.failed("a", now=0)
    limiter.failed("a", now=1)
    assert limiter.blocked("a", now=2)
    assert not limiter.blocked("a", now=20)
    assert not limiter.blocked("b", now=2)
    limiter.failed("a", now=30)
    limiter.succeeded("a")
    assert not limiter.blocked("a", now=31)
