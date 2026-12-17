"""PinSession end to end against the fake pin, through FakePinLink (no Bluetooth)."""

import asyncio
import dataclasses

import pytest

from relay import protocol as p
from relay.fake_pin import FakePin
from relay.link import FakePinLink, FrameFault
from relay.session import DownloadedChunk, PinCommands, PinDisconnected, PinSession, SessionError, UnsupportedProtocol

ADPCM_10S = bytes(range(256)) * 317
SAMPLES_10S = 317 * 505
NOW_MS = 1_765_000_000_000


def session(link: FakePinLink, **kwargs: float) -> PinSession:
    options: dict[str, float] = {"response_timeout_s": 0.5, "frame_timeout_s": 0.2, "idle_timeout_s": 5.0}
    options.update(kwargs)
    return PinSession(link, clock_ms=lambda: NOW_MS, **options)  # type: ignore[arg-type]


def pin_with(n_chunks: int, capacity_chunks: int = 8) -> FakePin:
    pin = FakePin(capacity_chunks=capacity_chunks)
    for _ in range(n_chunks):
        pin.record(ADPCM_10S, SAMPLES_10S)
    return pin


class Collector:
    """A sink that keeps the chunks and stops the session once it has `count` of them."""

    def __init__(self, count: int) -> None:
        self.count = count
        self.chunks: list[DownloadedChunk] = []
        self.stop = asyncio.Event()

    async def __call__(self, chunk: DownloadedChunk) -> None:
        self.chunks.append(chunk)
        if len(self.chunks) >= self.count:
            self.stop.set()

    @property
    def seqs(self) -> list[int]:
        return [c.chunk.header.seq for c in self.chunks]


async def run(sess: PinSession, sink: Collector) -> None:
    await asyncio.wait_for(sess.run(sink, stop=sink.stop), 5)


async def test_downloads_hands_over_and_acks_every_chunk() -> None:
    pin = pin_with(3)
    link = FakePinLink(pin, address="F4:12:FA:01:02:03")
    sink = Collector(3)
    await run(session(link), sink)

    assert sink.seqs == [0, 1, 2]
    assert all(c.chunk.payload == ADPCM_10S for c in sink.chunks)
    assert pin.status().ready_chunks == 0
    assert not link.connected
    first = sink.chunks[0]
    assert first.device_id == "pin-010203"
    # The fake pin's uptime is the end of the third chunk; the first one started 3 chunks earlier.
    assert first.start_epoch_ms == NOW_MS - 3 * (SAMPLES_10S * 1000 // 16_000)
    opcodes = [r[0] for r in link.requests]
    assert opcodes == [p.Opcode.GET, p.Opcode.ACK] * 3


async def test_ack_only_after_the_sink_returned() -> None:
    pin = pin_with(2)
    link = FakePinLink(pin)

    async def failing(_: DownloadedChunk) -> None:
        raise RuntimeError("server unreachable")

    with pytest.raises(RuntimeError):
        await asyncio.wait_for(session(link).run(failing), 5)
    assert [r[0] for r in link.requests] == [p.Opcode.GET]
    assert pin.status().ready_chunks == 2
    assert not link.connected


@pytest.mark.parametrize(
    "fault",
    [
        pytest.param(lambda seq, index, frame: None if index == 5 else frame, id="lost frame"),
        pytest.param(
            lambda seq, index, frame: frame[:-1] + bytes([frame[-1] ^ 0xFF]) if index == 3 else frame, id="bad CRC"
        ),
    ],
)
async def test_damaged_transfer_is_requested_again(fault: FrameFault) -> None:
    pin = pin_with(2)
    link = FakePinLink(pin)
    link.frame_faults.append(fault)
    sess = session(link)
    sink = Collector(2)
    await run(sess, sink)

    assert sink.seqs == [0, 1]
    assert sess.retries == 1
    assert [r[0] for r in link.requests] == [p.Opcode.GET, p.Opcode.GET, p.Opcode.ACK, p.Opcode.GET, p.Opcode.ACK]
    assert link.requests[0] == link.requests[1] == p.get_request(0)


async def test_gives_up_after_max_attempts() -> None:
    pin = pin_with(1)
    link = FakePinLink(pin)
    link.frame_faults.extend([lambda seq, index, frame: None] * 3)
    with pytest.raises(SessionError, match="failed 3 times"):
        await asyncio.wait_for(session(link, max_attempts=3).run(Collector(1)), 5)
    assert pin.status().ready_chunks == 1
    assert not link.connected


async def test_not_found_waits_for_a_status_notification() -> None:
    pin = FakePin()
    link = FakePinLink(pin)
    sink = Collector(1)
    sess = session(link)
    task = asyncio.create_task(sess.run(sink, stop=sink.stop))
    await asyncio.sleep(0.05)
    assert [r[0] for r in link.requests] == [p.Opcode.GET]  # NOT_FOUND, now waiting

    pin.record(ADPCM_10S, SAMPLES_10S)
    link.notify_status()
    await asyncio.wait_for(task, 5)
    assert sink.seqs == [0]
    assert pin.status().ready_chunks == 0


async def test_stop_while_idle() -> None:
    link = FakePinLink(FakePin())
    stop = asyncio.Event()
    task = asyncio.create_task(session(link).run(Collector(1), stop=stop))
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, 1)
    assert not link.connected


async def test_skips_chunks_lost_to_a_full_buffer(caplog: pytest.LogCaptureFixture) -> None:
    pin = pin_with(1, capacity_chunks=3)
    link = FakePinLink(pin)
    sink = Collector(4)
    task = asyncio.create_task(session(link).run(sink, stop=sink.stop))
    await asyncio.sleep(0.05)
    for _ in range(5):
        pin.record(ADPCM_10S, SAMPLES_10S)
    link.notify_status()
    await asyncio.wait_for(task, 5)
    assert sink.seqs == [0, 3, 4, 5]
    assert "chunks 1…2 are gone" in caplog.text


async def test_unknown_protocol_version_disconnects() -> None:
    pin = pin_with(1)
    newer = dataclasses.replace(pin.status(), protocol_version=2)
    pin.status = lambda: newer  # type: ignore[method-assign]
    link = FakePinLink(pin)
    with pytest.raises(UnsupportedProtocol, match="version 2"):
        await asyncio.wait_for(session(link).run(Collector(1)), 5)
    assert not link.connected
    assert link.requests == []


async def test_unknown_protocol_version_in_a_notification_disconnects() -> None:
    pin = FakePin()
    link = FakePinLink(pin)
    task = asyncio.create_task(session(link).run(Collector(1)))
    await asyncio.sleep(0.05)
    newer = dataclasses.replace(pin.status(), protocol_version=9)
    pin.status = lambda: newer  # type: ignore[method-assign]
    link.notify_status()
    with pytest.raises(UnsupportedProtocol):
        await asyncio.wait_for(task, 5)
    assert not link.connected


async def test_disconnect_during_a_transfer() -> None:
    pin = pin_with(1)
    link = FakePinLink(pin)
    link.disconnect_after_frames = 10
    sink = Collector(1)
    with pytest.raises(PinDisconnected):
        await asyncio.wait_for(session(link).run(sink), 5)
    assert sink.chunks == []
    assert pin.status().ready_chunks == 1


async def test_mtu_below_minimum_is_refused() -> None:
    link = FakePinLink(FakePin(mtu=23))
    with pytest.raises(SessionError, match="MTU 23"):
        await session(link).start()
    assert not link.connected


async def test_pin_restart_starts_again_from_seq_0() -> None:
    pin = pin_with(2)
    link = FakePinLink(pin)
    sink = Collector(3)
    task = asyncio.create_task(session(link).run(sink, stop=sink.stop))
    await asyncio.sleep(0.1)  # both chunks downloaded, then NOT_FOUND: waiting for a Status
    assert sink.seqs == [0, 1]

    # Simulated restart on the same link (in reality the link drops first): new boot_id, seq from 0.
    restarted = FakePin(boot_id=0x12345678)
    restarted.record(ADPCM_10S, SAMPLES_10S)
    link.pin = restarted
    link.notify_status()
    await asyncio.wait_for(task, 5)
    assert sink.seqs == [0, 1, 0]
    assert sink.chunks[2].chunk.header.boot_id == 0x12345678


class Wishes:
    """What the server answers while the pin is muted. Stops the session after `count` questions."""

    def __init__(self, *answers: PinCommands | None) -> None:
        self.answers = list(answers)
        self.asked = 0
        self.stop = asyncio.Event()

    async def __call__(self, device_id: str, status: p.Status) -> PinCommands | None:
        self.asked += 1
        answer = self.answers.pop(0)
        if not self.answers:
            self.stop.set()
        return answer


async def test_a_muted_pin_is_unmuted_without_sending_a_chunk() -> None:
    pin = pin_with(0)
    pin.state = p.State.MUTED
    link = FakePinLink(pin)
    wishes = Wishes(PinCommands(mute=True), None, PinCommands(mute=False))
    sess = session(link, muted_poll_s=0.01)
    await asyncio.wait_for(sess.run(Collector(1), ask=wishes, stop=wishes.stop), 5)
    assert pin.state is p.State.RECORDING
    assert [r for r in link.requests if r[0] == p.Opcode.MUTE] == [p.mute_request(False)]


async def test_a_muted_pin_can_be_put_to_sleep() -> None:
    pin = pin_with(0)
    pin.state = p.State.MUTED
    wishes = Wishes(PinCommands(mute=True, sleep_s=60))
    await asyncio.wait_for(session(FakePinLink(pin)).run(Collector(1), ask=wishes, stop=wishes.stop), 5)
    assert pin.sleep_s == 60


async def test_the_server_is_asked_at_a_steady_pace_even_if_the_pin_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    pin = pin_with(0)
    pin.state = p.State.MUTED
    answer = pin.write_control
    monkeypatch.setattr(pin, "write_control", lambda r: answer(r if r[0] == p.Opcode.GET else r[:1]))
    wishes = Wishes(*[PinCommands(mute=False, sleep_s=60)] * 1000)
    task = asyncio.create_task(session(FakePinLink(pin), muted_poll_s=0.05).run(Collector(1), ask=wishes))
    await asyncio.sleep(0.2)
    task.cancel()
    await asyncio.wait([task])
    assert 2 <= wishes.asked <= 5


async def test_the_server_is_not_asked_while_the_pin_records() -> None:
    wishes = Wishes()
    sink = Collector(2)
    sess = session(FakePinLink(pin_with(2)), idle_timeout_s=0.01)
    await asyncio.wait_for(sess.run(sink, ask=wishes, stop=sink.stop), 5)
    assert wishes.asked == 0
