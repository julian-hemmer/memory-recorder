from __future__ import annotations

import errno
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from recorder.api.main import create_app
from recorder.audio.spool import Spool
from recorder.config import Settings
from recorder.db.models import Chunk, Device, Recording
from recorder.ingest import sleep_seconds

from .factories import T0, at, count_rows

BLOCKS = 4
BODY = bytes(BLOCKS * 256)
SAMPLES = BLOCKS * 505
HEADERS = {
    "Authorization": "Bearer secret",
    "X-Relay-Id": "relay-laptop",
    "X-Device-Id": "pin-a1b2c3",
    "X-Boot-Id": "3f9a01c2",
    "X-Seq": "40",
    "X-Start-Ms": str(int(T0.timestamp() * 1000)),
    "X-Codec": "ima_adpcm_256",
    "X-Sample-Rate": "16000",
    "X-Samples": str(SAMPLES),
}
CHUNK_FILE = Path("pin-a1b2c3/3f9a01c2/0000000040.chunk")

MakeClient = Callable[..., TestClient]


@pytest.fixture
def spool(tmp_path: Path) -> Path:
    return tmp_path / "spool"


@pytest.fixture
def make_client(database_url: URL, spool: Path) -> Iterator[MakeClient]:
    clients: list[TestClient] = []

    def make(**ingest: int) -> TestClient:
        settings = Settings.model_validate(
            {
                "ingest": {"spool_dir": str(spool), **ingest},
                "secrets": {
                    "database_url": database_url.render_as_string(hide_password=False),
                    "relay_tokens": {"relay-laptop": "secret", "relay-phone": "other"},
                },
            }
        )
        client = TestClient(create_app(settings), raise_server_exceptions=False)
        client.__enter__()
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def client(make_client: MakeClient) -> TestClient:
    return make_client()


def spooled(spool: Path) -> list[Path]:
    return sorted(path.relative_to(spool) for path in spool.rglob("*") if path.is_file())


def test_a_chunk_is_recorded_and_spooled(client: TestClient, session: Session, spool: Path) -> None:
    telemetry = {"X-Battery-Mv": "3900", "X-Dropped-Chunks": "2", "X-Buffer-Ready": "5", "X-Gap-Before": "1"}
    response = client.post("/ingest", headers=HEADERS | telemetry, content=BODY)
    assert response.status_code == 200
    answer = response.json()
    server_time = answer.pop("server_time_ms")
    assert abs(server_time / 1000 - datetime.now(UTC).timestamp()) < 60
    assert answer == {"accepted": True, "dup": False, "mute": False, "sleep_s": None}

    assert spooled(spool) == [CHUNK_FILE]
    assert (spool / CHUNK_FILE).read_bytes() == BODY
    chunk = session.scalars(select(Chunk)).one()
    assert (chunk.seq, chunk.starts_at, chunk.codec) == (40, T0, "ima_adpcm_256")
    assert (chunk.sample_rate, chunk.n_samples, chunk.gap_before) == (16000, SAMPLES, True)
    assert (chunk.recording.boot_id, chunk.recording.started_at) == ("3f9a01c2", T0)
    assert chunk.recording.timezone == "Europe/Paris"
    device = session.scalars(select(Device)).one()
    assert (device.id, device.relay_id) == ("pin-a1b2c3", "relay-laptop")
    assert (device.battery_mv, device.dropped_chunks, device.buffer_ready) == (3900, 2, 5)
    assert device.last_seen_at is not None


def test_a_retry_is_a_duplicate_even_after_the_audio_was_processed(
    client: TestClient, session: Session, spool: Path
) -> None:
    client.post("/ingest", headers=HEADERS, content=BODY)
    (spool / CHUNK_FILE).unlink()
    answer = client.post("/ingest", headers=HEADERS, content=BODY).json()
    assert (answer["accepted"], answer["dup"]) == (True, True)
    assert spooled(spool) == []
    assert count_rows(session, "chunks") == 1


def test_concurrent_retries_store_the_chunk_once(client: TestClient, session: Session) -> None:
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda _: client.post("/ingest", headers=HEADERS, content=BODY).json(), range(4)))
    assert sorted(answer["dup"] for answer in answers) == [False, True, True, True]
    assert count_rows(session, "chunks") == 1


def test_same_seq_after_a_reboot_is_another_chunk(client: TestClient, session: Session) -> None:
    client.post("/ingest", headers=HEADERS, content=BODY)
    answer = client.post("/ingest", headers=HEADERS | {"X-Boot-Id": "00000001"}, content=BODY).json()
    assert answer["dup"] is False
    assert count_rows(session, "recordings") == 2


def test_the_recording_starts_at_its_earliest_chunk(client: TestClient, session: Session) -> None:
    earlier = {"X-Seq": "39", "X-Start-Ms": str(int(at(-10).timestamp() * 1000))}
    client.post("/ingest", headers=HEADERS, content=BODY)
    client.post("/ingest", headers=HEADERS | earlier, content=BODY)
    assert session.scalars(select(Recording)).one().started_at == at(-10)


def test_missing_telemetry_keeps_the_last_values_and_bad_telemetry_is_ignored(
    client: TestClient, session: Session
) -> None:
    client.post("/ingest", headers=HEADERS | {"X-Battery-Mv": "3900"}, content=BODY)
    bad = {"X-Seq": "41", "X-Battery-Mv": "-1", "X-Buffer-Ready": "lots"}
    assert client.post("/ingest", headers=HEADERS | bad, content=BODY).status_code == 200
    assert session.scalars(select(Device)).one().battery_mv == 3900


def test_a_muted_device_is_told_so_and_its_audio_discarded(client: TestClient, session: Session, spool: Path) -> None:
    session.add(Device(id="pin-a1b2c3", muted=True))
    session.commit()
    answer = client.post("/ingest", headers=HEADERS, content=BODY).json()
    assert (answer["accepted"], answer["dup"], answer["mute"]) == (False, False, True)
    assert spooled(spool) == []
    assert count_rows(session, "chunks") == 0


def test_a_muted_pin_learns_that_it_was_unmuted(client: TestClient, session: Session) -> None:
    session.add(Device(id="pin-a1b2c3", muted=True))
    session.commit()
    headers = {name: HEADERS[name] for name in ("Authorization", "X-Relay-Id", "X-Device-Id")}
    answer = client.get("/ingest", headers=headers | {"X-Battery-Mv": "3900"}).json()
    assert (answer["mute"], answer["sleep_s"]) == (True, None)
    assert answer["server_time_ms"] > 0
    device = session.scalars(select(Device)).one()
    session.refresh(device)
    assert (device.battery_mv, device.relay_id) == (3900, "relay-laptop")
    assert device.last_seen_at is not None

    device.muted, device.sleep_until = False, datetime.now(UTC) + timedelta(hours=1)
    session.commit()
    answer = client.get("/ingest", headers=headers).json()
    assert answer["mute"] is False
    assert 3500 < answer["sleep_s"] <= 3600


@pytest.mark.parametrize(
    ("change", "code"),
    [({"Authorization": "Bearer other"}, 401), ({"X-Relay-Id": ""}, 401), ({"X-Device-Id": "bad id"}, 400)],
)
def test_asking_needs_the_relay_token_and_a_device(client: TestClient, change: dict[str, str], code: int) -> None:
    assert client.get("/ingest", headers=HEADERS | change).status_code == code


def test_sleep_until_is_passed_on(client: TestClient, session: Session) -> None:
    session.add(Device(id="pin-a1b2c3", sleep_until=datetime.now(UTC) + timedelta(hours=1)))
    session.commit()
    assert 3500 < client.post("/ingest", headers=HEADERS, content=BODY).json()["sleep_s"] <= 3600


def test_sleep_seconds() -> None:
    assert sleep_seconds(None, T0) is None
    assert sleep_seconds(T0, T0) is None
    assert sleep_seconds(at(0.2), T0) == 1
    assert sleep_seconds(at(1_000_000), T0) == 86_400


@pytest.mark.parametrize(
    "headers",
    [
        {"Authorization": ""},
        {"Authorization": "Bearer wrong"},
        {"Authorization": "Basic secret"},
        {"Authorization": "Bearer other"},
        {"X-Relay-Id": "relay-phone"},
        {"X-Relay-Id": "unknown"},
    ],
)
def test_401_bad_token_or_relay_id(client: TestClient, session: Session, headers: dict[str, str]) -> None:
    assert client.post("/ingest", headers=HEADERS | headers, content=BODY).status_code == 401
    assert count_rows(session, "devices") == 0


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Device-Id": "../etc"},
        {"X-Device-Id": "x" * 65},
        {"X-Boot-Id": "3F9A01C2"},
        {"X-Seq": "-1"},
        {"X-Seq": "2147483648"},
        {"X-Seq": "1_0"},
        {"X-Start-Ms": "soon"},
        {"X-Start-Ms": "999999999999999"},
        {"X-Codec": "opus"},
        {"X-Sample-Rate": "8000"},
        {"X-Samples": "0"},
        {"X-Samples": str(SAMPLES + 1)},
        {"X-Samples": str(SAMPLES - 505)},
        {"X-Codec": "pcm_s16le"},
    ],
)
def test_400_bad_headers(client: TestClient, session: Session, spool: Path, headers: dict[str, str]) -> None:
    assert client.post("/ingest", headers=HEADERS | headers, content=BODY).status_code == 400
    assert count_rows(session, "devices") == 0
    assert spooled(spool) == []


@pytest.mark.parametrize("missing", [name for name in HEADERS if name not in ("Authorization", "X-Relay-Id")])
def test_400_missing_header(client: TestClient, missing: str) -> None:
    headers = {name: value for name, value in HEADERS.items() if name != missing}
    assert client.post("/ingest", headers=headers, content=BODY).status_code == 400


@pytest.mark.parametrize("body", [b"", BODY[:-1]])
def test_400_bad_body_length(client: TestClient, body: bytes) -> None:
    assert client.post("/ingest", headers=HEADERS, content=body).status_code == 400


def test_a_chunk_closed_early_has_a_padded_last_block(client: TestClient) -> None:
    headers = HEADERS | {"X-Samples": str(SAMPLES - 504)}
    assert client.post("/ingest", headers=headers, content=BODY).status_code == 200


def test_pcm_is_accepted(client: TestClient) -> None:
    headers = HEADERS | {"X-Codec": "pcm_s16le", "X-Samples": "100"}
    assert client.post("/ingest", headers=headers, content=bytes(200)).status_code == 200


def test_413_body_too_large(make_client: MakeClient) -> None:
    client = make_client(max_chunk_bytes=len(BODY) - 1)
    assert client.post("/ingest", headers=HEADERS, content=BODY).status_code == 413


def test_503_when_the_spool_is_full_then_the_retry_is_accepted(
    make_client: MakeClient, session: Session, spool: Path
) -> None:
    client = make_client(spool_max_bytes=len(BODY), retry_after_s=7)
    assert client.post("/ingest", headers=HEADERS, content=BODY).status_code == 200
    following = HEADERS | {"X-Seq": "41"}
    refused = client.post("/ingest", headers=following, content=BODY)
    assert (refused.status_code, refused.headers["Retry-After"]) == (503, "7")
    assert count_rows(session, "chunks") == 1
    assert client.post("/ingest", headers=HEADERS, content=BODY).json()["dup"] is True

    (spool / CHUNK_FILE).unlink()
    answer = client.post("/ingest", headers=following, content=BODY).json()
    assert (answer["accepted"], answer["dup"]) == (True, False)


@pytest.mark.parametrize(("code", "status"), [(errno.ENOSPC, 503), (errno.EACCES, 500)])
def test_a_chunk_that_cannot_be_written_is_not_recorded(
    client: TestClient, session: Session, monkeypatch: pytest.MonkeyPatch, code: int, status: int
) -> None:
    def fail(self: Spool, path: Path, data: bytes) -> None:
        raise OSError(code, "no")

    monkeypatch.setattr(Spool, "write", fail)
    assert client.post("/ingest", headers=HEADERS, content=BODY).status_code == status
    assert count_rows(session, "chunks") == 0


def test_deleting_a_device_removes_its_chunks(client: TestClient, engine: Engine) -> None:
    client.post("/ingest", headers=HEADERS, content=BODY)
    with Session(engine) as session:
        session.delete(session.scalars(select(Device)).one())
        session.commit()
        assert count_rows(session, "chunks") == 0
