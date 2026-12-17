"""Forwarder against a mock server, then with PinSession and the fake pin (no network, no Bluetooth)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

import httpx
import pytest

from relay import protocol as p
from relay.fake_pin import FakePin
from relay.forward import Forwarder, Unauthorized
from relay.link import FakePinLink
from relay.session import DownloadedChunk, PinCommands, PinDisconnected, PinSession

ADPCM_10S = bytes(range(256)) * 317
SAMPLES_10S = 317 * 505
NOW_MS = 1_765_000_000_000
TOKEN = "s3cret-token"

Answer = httpx.Response | Exception


def ok(**fields: object) -> httpx.Response:
    answer = {"accepted": True, "dup": False, "mute": False, "sleep_s": None, "server_time_ms": NOW_MS}
    return httpx.Response(200, json=answer | fields)


class Server:
    """Gives the scripted answers in order, then accepts everything. Records requests and waits."""

    def __init__(self, *answers: Answer, default: Callable[[], httpx.Response] = ok) -> None:
        self.answers = list(answers)
        self.default = default
        self.requests: list[httpx.Request] = []
        self.waits: list[float] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if self.answers else self.default()
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        await asyncio.sleep(0)

    def forwarder(self) -> Forwarder:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.handle))
        return Forwarder(client, "http://server:8000/", relay_id="relay-laptop", token=TOKEN, sleep=self.sleep)

    @property
    def seqs(self) -> list[int]:
        return [int(request.headers["X-Seq"]) for request in self.requests]


def item(**status: int) -> DownloadedChunk:
    pin = FakePin()
    pin.capture_overflow()
    chunk = pin.record(ADPCM_10S, SAMPLES_10S)
    assert chunk is not None
    for name, value in status.items():
        setattr(pin, name, value)
    return DownloadedChunk(chunk, "pin-a1b2c3", NOW_MS, pin.status())


async def test_request_follows_the_ingest_protocol() -> None:
    server = Server()
    assert await server.forwarder()(item(battery_mv=3900, dropped_chunks=2)) == PinCommands(mute=False, sleep_s=None)
    (request,) = server.requests
    assert (request.method, str(request.url)) == ("POST", "http://server:8000/ingest")
    assert request.content == ADPCM_10S
    expected = {
        "Content-Type": "application/octet-stream",
        "Authorization": f"Bearer {TOKEN}",
        "X-Relay-Id": "relay-laptop",
        "X-Device-Id": "pin-a1b2c3",
        "X-Boot-Id": "3f9a01c2",
        "X-Seq": "0",
        "X-Start-Ms": str(NOW_MS),
        "X-Codec": "ima_adpcm_256",
        "X-Sample-Rate": "16000",
        "X-Samples": "160085",
        "X-Gap-Before": "1",
        "X-Battery-Mv": "3900",
        "X-Dropped-Chunks": "2",
        "X-Buffer-Ready": "1",
    }
    assert {name: request.headers.get(name) for name in expected} == expected


async def test_unknown_battery_is_not_sent() -> None:
    server = Server()
    await server.forwarder()(item())
    assert "X-Battery-Mv" not in server.requests[0].headers


@pytest.mark.parametrize("fields", [{"dup": True}, {"accepted": False, "mute": True}])
async def test_duplicates_and_discarded_chunks_are_settled(fields: dict[str, bool]) -> None:
    server = Server(ok(**fields))
    assert await server.forwarder()(item()) is not None
    assert len(server.requests) == 1


@pytest.mark.parametrize("code", [400, 413])
async def test_refused_for_good_is_settled_and_logged(code: int, caplog: pytest.LogCaptureFixture) -> None:
    server = Server(httpx.Response(code, json={"detail": "X-Samples is wrong"}))
    assert await server.forwarder()(item()) is None
    assert len(server.requests) == 1
    assert "X-Samples is wrong" in caplog.text


async def test_401_raises_without_retrying_or_leaking_the_token(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    server = Server(httpx.Response(401))
    with pytest.raises(Unauthorized, match="relay-laptop") as exc:
        await server.forwarder()(item())
    assert len(server.requests) == 1
    assert TOKEN not in str(exc.value) + caplog.text


@pytest.mark.parametrize(
    ("retry_after", "wait"),
    [("7", 7.0), ("0", 1.0), ("999999", 600.0), ("Wed, 21 Oct 2026 07:28:00 GMT", 1.0), (None, 1.0)],
)
async def test_503_waits_retry_after(retry_after: str | None, wait: float) -> None:
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    server = Server(httpx.Response(503, headers=headers))
    await server.forwarder()(item())
    assert server.waits == [wait]
    assert len(server.requests) == 2


async def test_network_errors_back_off_exponentially_up_to_a_limit() -> None:
    errors: list[Answer] = [httpx.ConnectError("refused"), httpx.ReadTimeout("slow")] * 4
    server = Server(*errors)
    await server.forwarder()(item())
    assert server.waits == [1, 2, 4, 8, 16, 32, 60, 60]


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(httpx.Response(500), id="server error"),
        pytest.param(httpx.Response(404), id="wrong URL"),
        pytest.param(httpx.Response(302, headers={"Location": "http://portal/"}), id="redirect"),
        pytest.param(httpx.Response(200, text="<html>Log in to the Wi-Fi</html>"), id="captive portal"),
        pytest.param(httpx.Response(200, json={"status": "ok"}), id="another service"),
    ],
)
async def test_anything_else_never_counts_as_received(answer: httpx.Response) -> None:
    server = Server(answer)
    assert await server.forwarder()(item()) is not None
    assert len(server.requests) == 2


@pytest.mark.parametrize(("sleep_s", "expected"), [(60, 60), (1_000_000, 86_400), (0, None), (-5, None), ("x", None)])
async def test_sleep_is_kept_within_what_the_pin_accepts(sleep_s: object, expected: int | None) -> None:
    commands = await Server(ok(sleep_s=sleep_s)).forwarder()(item())
    assert commands is not None
    assert commands.sleep_s == expected


# -- with the session and the fake pin ----------------------------------------------------------------------------


def pin_with(n_chunks: int) -> FakePin:
    pin = FakePin()
    for _ in range(n_chunks):
        pin.record(ADPCM_10S, SAMPLES_10S)
    return pin


def start(link: FakePinLink, server: Server) -> asyncio.Task[None]:
    session = PinSession(link, response_timeout_s=0.5, frame_timeout_s=0.2, clock_ms=lambda: NOW_MS)
    return asyncio.create_task(session.run(server.forwarder()))


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110
            await asyncio.sleep(0.005)


async def cancel(task: asyncio.Task[None]) -> None:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def opcodes(link: FakePinLink) -> list[int]:
    return [request[0] for request in link.requests]


async def test_chunks_are_acked_once_the_server_has_them() -> None:
    pin, server = pin_with(3), Server(httpx.ConnectError("down"), httpx.Response(503), ok(), ok(dup=True))
    link = FakePinLink(pin)
    task = start(link, server)
    await until(lambda: pin.status().ready_chunks == 0)
    await cancel(task)
    assert server.seqs == [0, 0, 0, 1, 2]
    assert not link.connected


async def test_chunks_stay_on_the_pin_while_the_server_is_down() -> None:
    pin, server = pin_with(2), Server(default=lambda: httpx.Response(500))
    link = FakePinLink(pin)
    task = start(link, server)
    await until(lambda: len(server.requests) > 5)
    await cancel(task)
    assert pin.status().ready_chunks == 2
    assert p.Opcode.ACK not in opcodes(link)


async def test_401_keeps_the_chunks_on_the_pin() -> None:
    pin, server = pin_with(2), Server(httpx.Response(401))
    link = FakePinLink(pin)
    with pytest.raises(Unauthorized):
        await asyncio.wait_for(start(link, server), 5)
    assert pin.status().ready_chunks == 2
    assert not link.connected


async def test_mute_is_passed_on_once_after_the_ack_then_unmute() -> None:
    pin, server = pin_with(3), Server(ok(accepted=False, mute=True), ok(accepted=False, mute=True), ok(mute=False))
    link = FakePinLink(pin)
    task = start(link, server)
    await until(lambda: len(server.requests) == 3 and pin.state is p.State.RECORDING)
    await cancel(task)
    commands = [request for request in link.requests if request[0] != p.Opcode.GET]
    assert commands == [
        p.ack_request(0),
        p.mute_request(True),
        p.ack_request(1),
        p.ack_request(2),
        p.mute_request(False),
    ]


async def test_sleep_is_sent_once_the_buffer_is_empty() -> None:
    pin, server = pin_with(3), Server(ok(sleep_s=62), ok(sleep_s=61), ok(sleep_s=60))
    link = FakePinLink(pin)
    task = start(link, server)
    await until(lambda: pin.sleep_s is not None)
    await asyncio.sleep(0.05)
    assert pin.sleep_s == 60
    assert pin.status().ready_chunks == 0
    assert opcodes(link).count(p.Opcode.SLEEP) == 1
    assert opcodes(link)[-1] == p.Opcode.SLEEP  # nothing is asked from a pin that is going to sleep
    link.drop()
    with pytest.raises(PinDisconnected):
        await asyncio.wait_for(task, 5)


async def test_a_cancelled_sleep_is_not_sent() -> None:
    pin, server = pin_with(2), Server(ok(sleep_s=60), ok(sleep_s=None))
    link = FakePinLink(pin)
    task = start(link, server)
    await until(lambda: pin.status().ready_chunks == 0)
    await asyncio.sleep(0.05)
    await cancel(task)
    assert p.Opcode.SLEEP not in opcodes(link)


async def test_a_refused_command_does_not_stop_the_audio(monkeypatch: pytest.MonkeyPatch) -> None:
    pin, server = pin_with(3), Server(default=lambda: ok(mute=True))
    answer = pin.write_control

    def refuse_mute(request: bytes) -> object:
        return answer(request[:1] if request[0] == p.Opcode.MUTE else request)

    monkeypatch.setattr(pin, "write_control", refuse_mute)
    link = FakePinLink(pin)
    task = start(link, server)
    await until(lambda: pin.status().ready_chunks == 0)
    await cancel(task)
    assert opcodes(link).count(p.Opcode.MUTE) == 1


def wanted(**fields: object) -> httpx.Response:
    return httpx.Response(200, json={"mute": True, "sleep_s": None, "server_time_ms": NOW_MS} | fields)


async def test_ask_follows_the_ingest_protocol() -> None:
    server = Server(wanted(mute=False, sleep_s=60))
    assert await server.forwarder().ask("pin-a1b2c3", item(battery_mv=3900).status) == PinCommands(False, 60)
    (request,) = server.requests
    assert (request.method, str(request.url), request.content) == ("GET", "http://server:8000/ingest", b"")
    expected = {"Authorization": f"Bearer {TOKEN}", "X-Relay-Id": "relay-laptop", "X-Device-Id": "pin-a1b2c3"}
    expected |= {"X-Battery-Mv": "3900", "X-Dropped-Chunks": "0", "X-Buffer-Ready": "1"}
    assert {name: request.headers.get(name) for name in expected} == expected


async def test_ask_without_an_answer_is_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    server = Server(
        httpx.ConnectError("refused"),
        httpx.ConnectError("refused"),
        httpx.Response(405),
        httpx.Response(200, text="hi"),
    )
    forwarder = server.forwarder()
    for _ in range(4):
        assert await forwarder.ask("pin-a1b2c3", item().status) is None
    assert server.waits == []  # asking again is up to the session
    assert len(caplog.records) == 3
    server.answers = [httpx.Response(401)]
    with pytest.raises(Unauthorized):
        await forwarder.ask("pin-a1b2c3", item().status)
