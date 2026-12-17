"""`relay run`: keep a session open with the pin and forward its chunks, for as long as the process lives.

A pin out of range, a Bluetooth error or a failed session leads to a new connection. Only what needs a person stops
it: `Unauthorized` and `UnsupportedProtocol`. Audio waits on the pin in the meantime.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable

import httpx

from .config import Config
from .forward import Forwarder, Unauthorized
from .link import PinLink
from .protocol import Status, device_id
from .session import DownloadedChunk, PinCommands, PinSession, SessionError, UnsupportedProtocol
from .state import RelayState

log = logging.getLogger(__name__)


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


class Relay:
    def __init__(
        self,
        config: Config,
        client: httpx.AsyncClient,
        connect: Callable[[str], Awaitable[PinLink]],
        *,
        report: Callable[[RelayState], None] = lambda _: None,
        first_backoff_s: float = 1.0,
        max_backoff_s: float = 10.0,  # short: the pin holds minutes of audio, and it may be in range only briefly
        open_timeout_s: float = 90.0,  # a backstop: each step has its own, shorter limit
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._pin = config.pin
        self._connect = connect
        self._report = report
        self._first_backoff_s = first_backoff_s
        self._max_backoff_s = max_backoff_s
        self._open_timeout_s = open_timeout_s
        self._sleep = sleep
        self._forwarder = Forwarder(
            client,
            config.server,
            relay_id=config.relay_id,
            token=config.token,
            on_retry=self._server_problem,
            sleep=sleep,
        )
        now = _now_ms()
        self.state = RelayState(
            pid=os.getpid(),
            started_ms=now,
            server=config.server,
            relay_id=config.relay_id,
            pin=config.pin,
            device_id=device_id(config.pin),
            link_since_ms=now,
        )

    async def run(self) -> None:
        """Until cancelled. Raises `Unauthorized` or `UnsupportedProtocol`."""
        self._report(self.state)
        log.info("%s: looking for the pin (%s)", self.state.device_id, self._pin)
        backoff_s = self._first_backoff_s
        problem = None
        try:
            while True:
                session = None
                try:
                    session = await self._open()
                    backoff_s, problem = self._first_backoff_s, None
                    await session.run(self._forward, ask=self._ask)
                except UnsupportedProtocol:
                    raise
                except (SessionError, _ConnectError) as exc:
                    self._link_lost(str(exc))
                    if str(exc) != problem:  # once, not at every attempt while the pin is away
                        problem = str(exc)
                        log.warning("%s: %s; will keep trying", self.state.device_id, problem)
                await self._sleep(backoff_s)
                backoff_s = min(backoff_s * 2, self._max_backoff_s)
        except (Unauthorized, UnsupportedProtocol) as exc:
            self.state.stopped = str(exc)
            raise
        finally:
            self._link_lost(self.state.link_problem)

    async def _open(self) -> PinSession:
        """Any error here is worth another try: BlueZ, D-Bus and bleak have many ways to fail."""
        try:
            async with asyncio.timeout(self._open_timeout_s):
                link = await self._connect(self._pin)
                session = PinSession(link, on_change=lambda: self._session_changed(session))
                await session.start()
        except SessionError:
            raise
        except Exception as exc:
            raise _ConnectError(f"cannot connect: {str(exc).rstrip('.') or type(exc).__name__}") from exc
        return session

    async def _forward(self, item: DownloadedChunk) -> PinCommands | None:
        commands = await self._forwarder(item)
        state = self.state
        state.server_problem = None
        state.settled += 1
        state.refused += commands is None
        state.last_seq = item.chunk.header.seq
        state.last_start_ms = item.start_epoch_ms
        state.last_settled_ms = _now_ms()
        self._report(state)
        return commands

    async def _ask(self, device_id: str, status: Status) -> PinCommands | None:
        commands = await self._forwarder.ask(device_id, status)
        if commands is not None and self.state.server_problem is not None:
            self.state.server_problem = None
            self._report(self.state)
        return commands

    # -- state for `relay status` ---------------------------------------------------------------------------------

    def _session_changed(self, session: PinSession) -> None:
        if session.error is not None:
            self._link_lost(str(session.error))
        elif session.status is not None:
            if not self.state.connected:
                self.state.connected = True
                self.state.link_since_ms = _now_ms()
            self.state.status = session.status.pack().hex()
            self.state.status_ms = session.status_at_ms
            self._report(self.state)

    def _link_lost(self, problem: str | None) -> None:
        if self.state.connected:
            self.state.connected = False
            self.state.link_since_ms = _now_ms()
        self.state.link_problem = problem
        self._report(self.state)

    def _server_problem(self, problem: str) -> None:
        if self.state.server_problem is None:
            self.state.server_problem_since_ms = _now_ms()
        self.state.server_problem = problem
        self._report(self.state)


class _ConnectError(Exception):
    pass
