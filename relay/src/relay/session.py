"""One connection to a pin: download every chunk, hand it over, then ACK it (docs/protocol/ble.md, "Typical session").

The session does not know what happens to a chunk: it awaits a `ChunkSink` and sends ACK only if the sink returned.
A sink that raises stops the session without ACK, so the chunk stays on the pin and is downloaded again next time
(`Forwarder` sends to the server there; `relay dump` writes files).
The sink may return `PinCommands`: MUTE is sent after the ACK when the pin's state differs, SLEEP once the pin has no
chunk left, because sleeping loses its buffer.
A muted pin makes no chunks, so nothing would ever tell that it was unmuted: the session then calls `AskServer` instead.

Errors:
- a missing frame, a bad CRC or a transfer that stalls → GET the same seq again, up to `max_attempts` times;
- NOT_FOUND → nothing to download: wait for a Status notification (the pin sends one at least every 60 s);
- an unknown `protocol_version` → disconnect and raise `UnsupportedProtocol`;
- the link drops → `PinDisconnected` (reconnecting is the caller's job: relay/run.py).
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .link import PinLink
from .protocol import (
    MIN_MTU,
    PROTOCOL_VERSION,
    Chunk,
    ChunkAssembler,
    Opcode,
    ProtocolError,
    Response,
    Result,
    State,
    Status,
    ack_request,
    chunk_start_epoch_ms,
    device_id,
    get_request,
    mute_request,
    sleep_request,
)

log = logging.getLogger(__name__)


class SessionError(Exception):
    """The session cannot go on; the link has been closed."""


class PinDisconnected(SessionError):
    pass


class UnsupportedProtocol(SessionError):
    def __init__(self, version: int) -> None:
        super().__init__(
            f"the pin speaks BLE protocol version {version}, this relay supports {PROTOCOL_VERSION}: "
            "update the relay or the firmware"
        )
        self.version = version


@dataclass(frozen=True)
class DownloadedChunk:
    """A checked chunk, with what the ingest protocol needs to forward it."""

    chunk: Chunk
    device_id: str
    start_epoch_ms: int
    status: Status  # the most recent Status when the chunk was received


@dataclass(frozen=True)
class PinCommands:
    """What the server wants from the pin. None: nothing to ask."""

    mute: bool | None = None
    sleep_s: int | None = None


ChunkSink = Callable[[DownloadedChunk], Awaitable[PinCommands | None]]
AskServer = Callable[[str, Status], Awaitable[PinCommands | None]]  # device id, latest Status; None: no answer


def _epoch_ms() -> int:
    return time.time_ns() // 1_000_000


class _Disconnected:
    pass


_DISCONNECTED = _Disconnected()


class PinSession:
    def __init__(
        self,
        link: PinLink,
        *,
        response_timeout_s: float = 5.0,
        frame_timeout_s: float = 3.0,
        idle_timeout_s: float = 90.0,
        busy_retry_s: float = 0.5,
        muted_poll_s: float = 10.0,
        max_attempts: int = 5,
        clock_ms: Callable[[], int] = _epoch_ms,
        on_change: Callable[[], None] = lambda: None,
    ) -> None:
        self.link = link
        self.device_id = device_id(link.address)
        self.response_timeout_s = response_timeout_s
        self.frame_timeout_s = frame_timeout_s
        self.idle_timeout_s = idle_timeout_s
        self.busy_retry_s = busy_retry_s
        self.muted_poll_s = muted_poll_s
        self.max_attempts = max_attempts
        self._clock_ms = clock_ms
        self._on_change = on_change  # called when `status` or `error` changes
        self._responses: asyncio.Queue[Response | _Disconnected] = asyncio.Queue()
        self._frames: asyncio.Queue[bytes | _Disconnected] = asyncio.Queue()
        self._status_changed = asyncio.Event()
        self.error: SessionError | None = None
        self.status: Status | None = None
        self.status_at_ms = 0
        self._next_seq = 0
        self._sleep_s: int | None = None  # asked by the server, sent once the pin's buffer is empty
        self._refused: set[Opcode] = set()  # commands this pin does not accept: not sent again
        self.downloaded = 0
        self.retries = 0

    # -- listener (called by the link) ----------------------------------------------------------------------------

    def on_control(self, data: bytes) -> None:
        try:
            self._responses.put_nowait(Response.unpack(data))
        except ProtocolError as exc:
            log.warning("%s: ignored Control indication: %s", self.device_id, exc)

    def on_data(self, data: bytes) -> None:
        self._frames.put_nowait(data)

    def on_status(self, data: bytes) -> None:
        try:
            self._set_status(data)
        except SessionError as exc:
            self._fail(exc)
        except ProtocolError as exc:
            log.warning("%s: ignored Status notification: %s", self.device_id, exc)

    def on_disconnect(self) -> None:
        self._fail(PinDisconnected("the pin disconnected"))

    # -- session ------------------------------------------------------------------------------------------------

    async def start(self) -> Status:
        """Check the MTU, read Status and subscribe. Disconnects before raising."""
        try:
            if self.link.mtu < MIN_MTU:
                raise SessionError(f"negotiated MTU {self.link.mtu} is below the protocol minimum {MIN_MTU}")
            self._set_status(await self.link.read_status())
            await self.link.subscribe(self)
        except BaseException:
            await self.close()
            raise
        assert self.status is not None
        log.info(
            "%s: connected, MTU %d, firmware %s, boot %08x, %d chunk(s) ready, %d dropped",
            self.device_id,
            self.link.mtu,
            ".".join(map(str, self.status.firmware_version)),
            self.status.boot_id,
            self.status.ready_chunks,
            self.status.dropped_chunks,
        )
        return self.status

    async def run(self, sink: ChunkSink, *, ask: AskServer | None = None, stop: asyncio.Event | None = None) -> None:
        """Download, hand over and ACK chunks until `stop` is set (then returns) or the session fails (raises).

        `ask` is called every `muted_poll_s` while the pin is muted and has nothing left to send.
        The link is closed when this returns or raises.
        """
        try:
            if self.status is None:
                await self.start()
            while stop is None or not stop.is_set():
                if self._state() is State.GOING_TO_SLEEP:  # the link drops any moment now
                    await self._wait_for_status(stop)
                    continue
                downloaded = await self._download_next()
                if downloaded is None:
                    if self._sleep_s is not None:
                        await self._send_sleep(self._sleep_s)
                    elif ask is not None and self._state() is State.MUTED:
                        await self._ask_while_muted(ask, stop)
                    else:
                        await self._wait_for_status(stop)
                    continue
                commands = await sink(downloaded)
                await self._ack(downloaded.chunk.header.seq)
                if commands is not None:
                    await self._obey(commands)
        finally:
            await self.close()

    async def close(self) -> None:
        try:
            await self.link.disconnect()
        except Exception as exc:  # already gone, BlueZ error…: nothing more to do
            log.debug("%s: disconnect: %s", self.device_id, exc)

    # -- steps --------------------------------------------------------------------------------------------------

    async def _download_next(self) -> DownloadedChunk | None:
        """The next chunk, checked; None if the pin has none."""
        seq = self._next_seq
        for attempt in range(1, self.max_attempts + 1):
            response = await self._request(get_request(seq))
            if response.result is Result.NOT_FOUND:
                return None
            if response.result is Result.BUSY:
                await self._sleep(self.busy_retry_s)
                continue
            if response.result is not Result.OK:
                raise await self._abort(SessionError(f"GET {seq} answered {response.result.name}"))
            got_seq, n_frames = response.get_params()
            try:
                chunk = await self._receive(ChunkAssembler(got_seq, n_frames))
            except ProtocolError as exc:
                self.retries += 1
                log.warning("%s: seq %d attempt %d: %s, GET again", self.device_id, got_seq, attempt, exc)
                seq = got_seq
                continue
            if chunk.header.boot_id != self._boot_id():
                raise await self._abort(
                    SessionError(f"chunk {got_seq} is from boot {chunk.header.boot_id:08x}, not the current boot")
                )
            if got_seq != seq and self.downloaded:  # the first GET of a session asks for the oldest chunk, from 0
                log.warning("%s: chunks %d…%d are gone (buffer overflow)", self.device_id, seq, got_seq - 1)
            self.downloaded += 1
            assert self.status is not None
            start = chunk_start_epoch_ms(chunk.header.start_uptime_ms, self.status, self.status_at_ms)
            return DownloadedChunk(chunk, self.device_id, start, self.status)
        raise await self._abort(SessionError(f"GET {seq} failed {self.max_attempts} times"))

    async def _receive(self, assembler: ChunkAssembler) -> Chunk:
        while not assembler.complete:
            try:
                frame = await asyncio.wait_for(self._frames.get(), self.frame_timeout_s)
            except TimeoutError:
                raise ProtocolError(f"transfer stalled, missing frames {assembler.missing()[:10]}") from None
            if isinstance(frame, _Disconnected):
                raise self._raise_error()
            try:
                assembler.add(frame)
            except ProtocolError as exc:  # a late frame of an earlier transfer, for instance
                log.debug("%s: ignored Data frame: %s", self.device_id, exc)
        return assembler.chunk()

    async def _ack(self, seq: int) -> None:
        response = await self._request(ack_request(seq))
        if response.result is Result.NOT_FOUND:
            log.info("%s: ACK %d: already freed", self.device_id, seq)
        elif response.result is not Result.OK:
            raise await self._abort(SessionError(f"ACK {seq} answered {response.result.name}"))
        self._next_seq = seq + 1

    async def _ask_while_muted(self, ask: AskServer, stop: asyncio.Event | None) -> None:
        assert self.status is not None
        commands = await ask(self.device_id, self.status)
        if commands is not None:
            await self._obey(commands)
            if self._sleep_s is not None:  # nothing is left in the pin's buffer
                await self._send_sleep(self._sleep_s)
        if self._state() is State.MUTED:
            await self._wait_for_status(stop, self.muted_poll_s)

    async def _obey(self, commands: PinCommands) -> None:
        self._sleep_s = commands.sleep_s
        if commands.mute is not None:
            await self._send_mute(commands.mute)

    async def _send_mute(self, on: bool) -> None:
        wanted = State.MUTED if on else State.RECORDING
        if self._state() is not wanted and await self._command(mute_request(on)):
            self._set_state(wanted)

    async def _send_sleep(self, seconds: int) -> None:
        self._sleep_s = None
        if await self._command(sleep_request(seconds)):
            log.info("%s: sleeping for %d s", self.device_id, seconds)
            self._set_state(State.GOING_TO_SLEEP)

    async def _command(self, request: bytes) -> bool:
        """Whether the pin accepted it. A refusal must not stop the audio: it is logged, once."""
        opcode = Opcode(request[0])
        if opcode in self._refused:
            return False
        response = await self._request(request)
        if response.result is Result.OK:
            return True
        self._refused.add(opcode)
        log.warning("%s: the pin refused %s (%s)", self.device_id, opcode.name, response.result.name)
        return False

    async def _request(self, request: bytes) -> Response:
        opcode = Opcode(request[0])
        self._drain_frames()
        await self._link_call(lambda: self.link.write_control(request))
        while True:
            try:
                response = await asyncio.wait_for(self._responses.get(), self.response_timeout_s)
            except TimeoutError:
                error = SessionError(f"no answer to {opcode.name} within {self.response_timeout_s} s")
                raise await self._abort(error) from None
            if isinstance(response, _Disconnected):
                raise self._raise_error()
            if response.opcode is opcode:
                return response
            log.warning(
                "%s: ignored response to %s while waiting for %s", self.device_id, response.opcode.name, opcode.name
            )

    async def _wait_for_status(self, stop: asyncio.Event | None, timeout_s: float | None = None) -> None:
        self._status_changed.clear()
        waiters = [asyncio.ensure_future(self._status_changed.wait())]
        if stop is not None:
            waiters.append(asyncio.ensure_future(stop.wait()))
        try:
            await asyncio.wait(waiters, timeout=timeout_s or self.idle_timeout_s, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()
        if self.error is not None:
            raise self._raise_error()

    async def _sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
        if self.error is not None:
            raise self._raise_error()

    # -- state --------------------------------------------------------------------------------------------------

    def _set_status(self, data: bytes) -> None:
        status = Status.unpack(data)
        if status.protocol_version != PROTOCOL_VERSION:
            raise UnsupportedProtocol(status.protocol_version)
        if self.status is not None and status.boot_id != self.status.boot_id:
            log.warning("%s: the pin restarted (boot %08x), seq starts again from 0", self.device_id, status.boot_id)
            self._next_seq = 0
        self.status = status
        self.status_at_ms = self._clock_ms()
        self._status_changed.set()
        self._on_change()

    def _state(self) -> State:
        assert self.status is not None
        return self.status.state

    def _set_state(self, state: State) -> None:
        """Right after a command, without waiting for the pin to notify its new Status."""
        assert self.status is not None
        self.status = dataclasses.replace(self.status, state=state)
        self._on_change()

    def _boot_id(self) -> int:
        assert self.status is not None
        return self.status.boot_id

    def _fail(self, error: SessionError) -> None:
        if self.error is None:
            self.error = error
            self._on_change()
        self._responses.put_nowait(_DISCONNECTED)
        self._frames.put_nowait(_DISCONNECTED)
        self._status_changed.set()

    def _raise_error(self) -> SessionError:
        assert self.error is not None
        return self.error

    async def _abort(self, error: SessionError) -> SessionError:
        self._fail(error)
        await self.close()
        return error

    def _drain_frames(self) -> None:
        while not self._frames.empty():
            item = self._frames.get_nowait()
            if isinstance(item, _Disconnected):
                self._frames.put_nowait(item)
                return

    async def _link_call(self, call: Callable[[], Awaitable[None]]) -> None:
        if self.error is not None:
            raise self._raise_error()
        try:
            await call()
        except Exception as exc:
            if self.error is not None:
                raise self._raise_error() from exc
            raise await self._abort(PinDisconnected(f"the link failed: {exc}")) from exc
