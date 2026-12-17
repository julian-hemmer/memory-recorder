"""`relay run` against the fake pin and a mock server: reconnection, what stops it, and what `relay status` shows."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import httpx
import pytest

from relay import cli
from relay.config import Config
from relay.fake_pin import FakePin
from relay.forward import Unauthorized
from relay.link import BleakPinLink, FakePinLink
from relay.protocol import State
from relay.run import Relay
from relay.session import PinSession, UnsupportedProtocol
from relay.state import AlreadyRunning, RelayState, StateFile, describe

ADDRESS = "F4:12:FA:01:02:03"
CONFIG = Config("http://server:8000", "relay-laptop", ADDRESS, "s3cret-token")


def ok(**fields: object) -> httpx.Response:
    return httpx.Response(200, json={"accepted": True, "dup": False, "mute": False, "sleep_s": None} | fields)


class World:
    """A pin that can go out of range, a server that can fail, and a relay between them."""

    def __init__(self, n_chunks: int = 0) -> None:
        self.pin = FakePin()
        self.record(n_chunks)
        self.in_range = True
        self.links: list[FakePinLink] = []
        self.attempts = 0
        self.answer: Callable[[], httpx.Response] = ok
        self.muted = True  # what the server says of a pin that is already muted
        self.received: list[tuple[str, int]] = []  # (boot, seq) the server accepted
        self.waits: list[float] = []
        self.reports: list[RelayState] = []
        client = httpx.AsyncClient(transport=httpx.MockTransport(self._serve))
        self.relay = Relay(CONFIG, client, self._connect, report=self._report, sleep=self._sleep)

    def record(self, n_chunks: int) -> None:
        for _ in range(n_chunks):
            self.pin.record(bytes(256), 505)

    def _serve(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return ok(mute=self.muted) if self.answer is ok else self.answer()
        response = self.answer()
        if response.status_code == 200:
            self.received.append((request.headers["X-Boot-Id"], int(request.headers["X-Seq"])))
        return response

    async def _connect(self, address: str) -> FakePinLink:
        self.attempts += 1
        if not self.in_range:
            raise TimeoutError
        self.links.append(FakePinLink(self.pin, address=address))
        return self.links[-1]

    async def _sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        await asyncio.sleep(0.001)

    def _report(self, state: RelayState) -> None:
        self.reports.append(dataclasses.replace(state))

    @property
    def state(self) -> RelayState:
        return self.reports[-1] if self.reports else self.relay.state

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[asyncio.Task[None]]:
        task = asyncio.create_task(self.relay.run())
        try:
            yield task
        finally:
            task.cancel()
            await asyncio.wait([task])


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110
            await asyncio.sleep(0.005)


async def test_forwards_then_disconnects_when_stopped() -> None:
    world = World(3)
    async with world.running():
        await until(lambda: world.state.settled == 3 and world.pin.status().ready_chunks == 0)
        assert world.state.connected
    assert [seq for _, seq in world.received] == [0, 1, 2]
    assert not world.links[0].connected
    assert not world.state.connected


async def test_resumes_when_the_pin_comes_back(caplog: pytest.LogCaptureFixture) -> None:
    world = World(1)
    async with world.running():
        await until(lambda: world.pin.status().ready_chunks == 0)
        world.in_range = False
        world.links[0].drop()
        await until(lambda: world.attempts >= 8)
        assert not world.state.connected
        assert world.state.link_problem == "cannot connect: TimeoutError"
        assert world.waits[:6] == [1, 2, 4, 8, 10, 10]
        assert caplog.text.count("cannot connect") == 1  # not at every attempt

        world.record(2)
        world.in_range = True
        await until(lambda: world.pin.status().ready_chunks == 0)
        assert world.state.connected
    assert [seq for _, seq in world.received] == [0, 1, 2]
    assert "gone" not in caplog.text  # chunk 0 was delivered before, not lost


async def test_a_connection_that_hangs_is_tried_again() -> None:
    world = World(1)
    connect = world._connect

    async def hang_once(address: str) -> FakePinLink:
        link = await connect(address)
        if world.attempts == 1:
            await asyncio.Event().wait()
        return link

    world.relay._connect = hang_once
    world.relay._open_timeout_s = 0.05
    async with world.running():
        await until(lambda: world.pin.status().ready_chunks == 0)
    assert world.attempts == 2


async def test_link_lost_before_the_ack_sends_the_chunk_again() -> None:
    """The server sees a duplicate, and no audio is lost."""
    world = World(1)

    def drop_then_accept() -> httpx.Response:
        world.links[0].drop()
        return ok()

    world.answer = drop_then_accept
    async with world.running():
        await until(lambda: world.pin.status().ready_chunks == 0)
    assert [seq for _, seq in world.received] == [0, 0]
    assert len(world.links) == 2


async def test_follows_a_pin_that_restarted() -> None:
    world = World(2)
    async with world.running():
        await until(lambda: world.pin.status().ready_chunks == 0)
        world.pin = FakePin(boot_id=0x12345678)
        world.record(1)
        world.links[0].drop()
        await until(lambda: len(world.received) == 3)
    assert world.received[2] == ("12345678", 0)


async def test_server_down_keeps_the_audio_on_the_pin() -> None:
    world = World(2)
    world.answer = lambda: httpx.Response(502)
    async with world.running():
        await until(lambda: len(world.waits) >= 3)
        assert world.pin.status().ready_chunks == 2
        assert world.state.server_problem == "server answered 502"
        world.links[0].drop()  # seen at once, even while waiting for the server
        assert not world.state.connected

        world.answer = ok
        await until(lambda: world.pin.status().ready_chunks == 0)
        assert world.state.server_problem is None


async def test_unmuted_from_the_server(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World()
    world.pin.state = State.MUTED
    open_session = world.relay._open

    async def open_fast() -> PinSession:
        session = await open_session()
        session.muted_poll_s = 0.01
        return session

    monkeypatch.setattr(world.relay, "_open", open_fast)
    async with world.running():
        world.answer = lambda: httpx.Response(502)
        await until(lambda: world.state.server_problem == "server answered 502")
        world.answer = ok
        await until(lambda: world.state.server_problem is None)
        assert world.pin.state is State.MUTED
        world.muted = False
        await until(lambda: world.pin.state is State.RECORDING)
        world.record(1)
        world.links[0].notify_status()
        await until(lambda: world.state.settled == 1)


async def test_refused_token_stops_the_relay() -> None:
    world = World(1)
    world.answer = lambda: httpx.Response(401)
    async with world.running() as task:
        await asyncio.wait([task], timeout=5)
        with pytest.raises(Unauthorized):
            task.result()
    assert world.pin.status().ready_chunks == 1
    assert not world.links[0].connected
    assert "check its id and token" in (world.state.stopped or "")


async def test_unknown_protocol_stops_the_relay() -> None:
    world = World()
    newer = dataclasses.replace(world.pin.status(), protocol_version=2)
    world.pin.status = lambda: newer  # type: ignore[method-assign]
    async with world.running() as task:
        await asyncio.wait([task], timeout=5)
        with pytest.raises(UnsupportedProtocol):
            task.result()
    assert "version 2" in (world.state.stopped or "")


async def test_status_text() -> None:
    world = World(1)
    world.pin.battery_mv = 3910
    async with world.running():
        assert "no Status received yet" in describe(world.relay.state, running=True)
        await until(lambda: world.state.settled == 1)
        text = describe(world.state, running=True)
        for part in ("running since", "pin-010203", "connected since", "recording", "3.91 V", "last: seq 0"):
            assert part in text
        world.pin.state = State.MUTED
        world.links[0].notify_status()
        await until(lambda: "muted" in describe(world.state, running=True))
        world.answer = lambda: httpx.Response(400)
        world.pin.state = State.RECORDING
        world.record(1)
        world.links[0].notify_status()
        await until(lambda: world.state.settled == 2)
        assert "2 chunk(s) forwarded, 1 of them refused" in describe(world.state, running=True)
    assert "not running; its last state was" in describe(world.state, running=False)
    assert CONFIG.token not in repr(world.reports)


def test_state_file(tmp_path: Path) -> None:
    file = StateFile(tmp_path / "run")
    assert not file.running()
    assert file.read() is None
    state = World().relay.state
    with file.owned():
        file.write(state)
        assert file.running()
        assert file.read() == state
        with pytest.raises(AlreadyRunning), StateFile(tmp_path / "run").owned():
            pass
    assert not file.running()
    assert file.read() == state  # what happened last stays readable
    (tmp_path / "run" / "relay.json").write_text('{"from": "another version"}')
    assert file.read() is None


def test_state_file_never_stops_the_relay(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    file = StateFile(tmp_path / "missing")
    file.write(World().relay.state)
    file.write(World().relay.state)
    assert caplog.text.count("cannot write") == 1


def test_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert cli.main(["status"]) == 1
    assert "not running" in capsys.readouterr().out
    assert cli.main(["run", "--config", str(tmp_path / "none.toml")]) == 1
    assert "does not exist" in capsys.readouterr().err


async def test_takes_over_a_connection_left_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """A connected pin does not advertise: bleak would scan for its address in vain."""
    import bleak
    from bleak.backends.device import BLEDevice

    left_open = BLEDevice(ADDRESS, None, {"path": "/org/bluez/hci0/dev_F4_12_FA_01_02_03"})
    connected = [BLEDevice("F4:12:FA:00:00:00", None, {}), left_open]
    targets: list[object] = []

    class Adapter:
        @classmethod
        async def get(cls) -> Adapter:
            return cls()

        async def get_connected_devices(self, service_uuids: list[str]) -> list[BLEDevice]:
            return connected

    class Client:
        _backend = None

        def __init__(self, target: object, **_: object) -> None:
            targets.append(target)

        async def connect(self) -> None:
            pass

    monkeypatch.setattr(bleak, "BleakAdapter", Adapter)
    monkeypatch.setattr(bleak, "BleakClient", Client)
    monkeypatch.setattr(BleakPinLink, "__init__", lambda self, client, address: None)
    await BleakPinLink.connect(ADDRESS.lower())
    connected.clear()
    await BleakPinLink.connect(ADDRESS)
    assert targets == [left_open, ADDRESS]


async def test_bluez_not_answering_after_the_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Seen with the real pin: the link dropped during AcquireNotify, and BlueZ never answered the call."""
    import bleak

    disconnected = []

    class Adapter:
        @classmethod
        async def get(cls) -> Adapter:
            return cls()

        async def get_connected_devices(self, service_uuids: list[str]) -> list[object]:
            return []

    class Backend:
        async def _acquire_mtu(self) -> None:
            await asyncio.Event().wait()

    class Client:
        _backend = Backend()

        def __init__(self, target: object, **_: object) -> None:
            pass

        async def connect(self) -> None:
            pass

        async def disconnect(self) -> None:
            disconnected.append(True)

    monkeypatch.setattr(bleak, "BleakAdapter", Adapter)
    monkeypatch.setattr(bleak, "BleakClient", Client)
    monkeypatch.setattr(BleakPinLink, "__init__", lambda self, client, address: None)
    with pytest.raises(TimeoutError, match="did not answer"):
        await BleakPinLink.connect(ADDRESS, mtu_timeout_s=0.01)
    assert disconnected


@pytest.fixture(autouse=True)
def _info_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
