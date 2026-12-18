"""A client of the web UI that is already logged in, for the tests of its pages."""

from __future__ import annotations

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy.engine import URL

from recorder.api.main import create_app
from recorder.config import Settings

PASSWORD = "correct horse battery staple"
# Cheap on purpose: these tests log in many times
HASH = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(PASSWORD)


def make_settings(database_url: URL, web: dict[str, object] | None = None) -> Settings:
    secrets = {
        "database_url": database_url.render_as_string(hide_password=False),
        "session_secret": "test-secret",
        "web_password_hash": HASH,
    }
    return Settings.model_validate({"secrets": secrets, "web": web or {}})


def make_client(database_url: URL, web: dict[str, object] | None = None) -> TestClient:
    return TestClient(create_app(make_settings(database_url, web)), follow_redirects=False)


def log_in(client: TestClient, password: str = PASSWORD, next_path: str = "/") -> None:
    assert client.post("/login", content=f"password={password}&next={next_path}").status_code == 303
