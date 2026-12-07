from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
os.environ["RECORDER_CONFIG_DIR"] = str(ROOT / "config")
os.environ["RECORDER_WEB_DIR"] = str(ROOT / "web")
os.environ.pop("RECORDER_PROFILE", None)

TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://recorder:recorder@127.0.0.1:55432/recorder")
TOKENS = "pc-wav:tok-pc,pin-01:tok-pin"


def _reset_caches() -> None:
    from recorder import config, db

    config.get_settings.cache_clear()
    db.get_engine.cache_clear()
    db._sessionmaker.cache_clear()


@pytest.fixture(scope="session")
def db_url() -> str:
    from sqlalchemy import create_engine, text

    try:
        with create_engine(TEST_DB).connect() as conn:
            conn.execute(text("select 1"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"no test database at {TEST_DB} ({exc.__class__.__name__}); set TEST_DATABASE_URL")
    return TEST_DB


@pytest.fixture
def env(db_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Fresh schema, spool in tmp_path, known tokens and password."""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text

    from recorder.api.auth import hash_password

    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("DEVICE_TOKENS", TOKENS)
    monkeypatch.setenv("WEB_PASSWORD_HASH", hash_password("secret"))
    monkeypatch.setenv("SESSION_SECRET", "test-secret")
    monkeypatch.setenv("RECORDER__INGEST__SPOOL_DIR", str(tmp_path / "spool"))
    monkeypatch.setenv("RECORDER__WEB__HTTPS_ONLY_COOKIES", "false")
    monkeypatch.setenv("RECORDER__EMBEDDINGS__MODEL", "fake-embed")
    _reset_caches()
    with create_engine(db_url).begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    cfg = Config(str(ROOT / "server" / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "server" / "alembic"))
    command.upgrade(cfg, "head")

    from recorder.api import ingest

    ingest._seen = ingest._SeenChunks()
    yield tmp_path
    _reset_caches()
