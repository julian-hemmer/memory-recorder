"""/ingest against a real Postgres (TEST_DATABASE_URL), spool in a temp dir."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

PCM_1S = b"\x01\x00" * 16000


def headers(seq=0, token="tok-pc", device="pc-wav", **extra):
    h = {"Authorization": f"Bearer {token}", "X-Device-Id": device, "X-Boot-Id": "boot1", "X-Seq": str(seq),
         "X-Start-Ms": str(1_765_000_000_000 + seq * 1000), "X-Codec": "pcm_s16le", "X-Sample-Rate": "16000"}
    h.update(extra)
    return h


@pytest.fixture
def client(env):
    from recorder.api.main import create_app

    with TestClient(create_app()) as c:
        yield c


def spool_files(env):
    return sorted(p.name for p in (env / "spool").rglob("*") if p.is_file())


def test_auth_and_validation(client, env):
    assert client.post("/ingest", content=PCM_1S, headers=headers(token="nope")).status_code == 401
    assert client.post("/ingest", content=PCM_1S, headers=headers(device="pin-01")).status_code == 401
    assert client.post("/ingest", content=b"\x00" * 3, headers=headers()).status_code == 400
    assert client.post("/ingest", content=PCM_1S, headers=headers(**{"X-Codec": "mp3"})).status_code == 400
    assert client.post("/ingest", content=PCM_1S, headers=headers(**{"X-Sample-Rate": "8000"})).status_code == 400
    big = b"\x00" * 4_000_002
    assert client.post("/ingest", content=big, headers=headers()).status_code == 413
    assert spool_files(env) == []


def test_accept_dedupe_and_recording(client, env):
    r = client.post("/ingest", content=PCM_1S, headers=headers(**{"X-Scenario": "work", "X-Source-Sha256": "ab" * 32,
                                                                  "X-Recording-Label": "test.wav"}))
    assert r.status_code == 200
    body = r.json()
    assert body["mute"] is False and body["accepted"] is True and body["dup"] is False
    assert body["upload_interval_s"] == 60
    assert spool_files(env) == ["00000000.bin", "00000000.json"]
    again = client.post("/ingest", content=PCM_1S, headers=headers())
    assert again.json()["dup"] is True

    from recorder.db import session_scope
    from recorder.models import Recording

    with session_scope() as db:
        rec = db.query(Recording).one()
        assert (rec.source, rec.scenario, rec.label) == ("wav", "work", "test.wav")
        assert rec.started_at == datetime.fromtimestamp(1_765_000_000, UTC)


def test_spool_backpressure(client, env, monkeypatch):
    monkeypatch.setenv("RECORDER__INGEST__SPOOL_MAX_BYTES", str(len(PCM_1S) * 2))
    from recorder.config import get_settings

    get_settings.cache_clear()
    assert client.post("/ingest", content=PCM_1S, headers=headers(0)).status_code == 200
    assert client.post("/ingest", content=PCM_1S, headers=headers(1)).status_code == 200
    busy = client.post("/ingest", content=PCM_1S, headers=headers(2))
    assert busy.status_code == 503 and busy.headers["Retry-After"] == "30"
    assert len(spool_files(env)) == 4
    monkeypatch.setenv("RECORDER__INGEST__SPOOL_MAX_BYTES", str(len(PCM_1S) * 3))
    get_settings.cache_clear()
    assert client.post("/ingest", content=PCM_1S, headers=headers(2)).json()["dup"] is False  # retry accepted


def test_mute_poll_and_sleep(client, env):
    from recorder.db import session_scope
    from recorder.models import Device

    assert client.post("/ingest", content=b"", headers=headers(device="pin-01", token="tok-pin")).json()["accepted"]
    with session_scope() as db:
        dev = db.get(Device, "pin-01")
        dev.muted = True
        dev.sleep_until = datetime.now(UTC) + timedelta(hours=1)
    r = client.post("/ingest", content=PCM_1S, headers=headers(seq=1, device="pin-01", token="tok-pin")).json()
    assert r["mute"] is True and r["accepted"] is False and 3500 < r["sleep_s"] <= 3600
    assert spool_files(env) == []  # muted: discarded
    r = client.post("/ingest", content=b"", headers=headers(seq=2, device="pin-01", token="tok-pin")).json()
    assert r["sleep_s"] is None  # one-shot


def test_web_requires_login(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.post("/login", data={"password": "wrong"}).status_code == 200
    r = client.post("/login", data={"password": "secret"}, follow_redirects=False)
    assert r.status_code == 303
    for page in ("/", "/recordings", "/stats", "/runs", "/ask", "/settings", "/search?q=budget"):
        assert client.get(page).status_code == 200, page
