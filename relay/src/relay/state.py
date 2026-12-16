"""What `relay run` is doing, shared with `relay status` through a small file in the user's runtime directory.

The file holds no audio and no token. A lock held by `relay run` tells whether it is still alive, and prevents a
second one: BlueZ would let both use the same connection, and each would get the other's answers.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from .protocol import Status

log = logging.getLogger(__name__)


class AlreadyRunning(Exception):
    pass


@dataclass
class RelayState:
    """Times are epoch ms."""

    pid: int
    started_ms: int
    server: str
    relay_id: str
    pin: str
    device_id: str
    connected: bool = False
    link_since_ms: int = 0
    link_problem: str | None = None  # why the last connection, or attempt, failed
    status: str | None = None  # the last Status, as the pin sent it, in hex
    status_ms: int = 0
    server_problem: str | None = None  # a chunk is waiting because of this
    server_problem_since_ms: int = 0
    settled: int = 0  # chunks the server answered for good, so ACKed to the pin
    refused: int = 0  # of those, the ones it refused (400, 413): lost
    last_seq: int | None = None
    last_start_ms: int = 0
    last_settled_ms: int = 0
    stopped: str | None = None  # why the relay gave up


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR")
    return (Path(base) if base else Path.home() / ".local" / "state") / "memory-recorder"


class StateFile:
    def __init__(self, directory: Path) -> None:
        self._dir = directory
        self._path = directory / "relay.json"
        self._lock = directory / "relay.lock"
        self._failed = False

    @contextlib.contextmanager
    def owned(self) -> Iterator[None]:
        """Held by `relay run` for as long as it runs."""
        self._dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self._lock.open("a") as f:
            for _ in range(10):
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(0.05)  # `relay status` takes the lock for an instant
            else:
                raise AlreadyRunning("`relay run` is already running")
            yield

    def running(self) -> bool:
        try:
            with self._lock.open() as f:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except FileNotFoundError:
            return False
        except BlockingIOError:
            return True
        return False

    def write(self, state: RelayState) -> None:
        """Never raises: the audio matters more than the status."""
        temporary = self._path.with_suffix(".tmp")
        try:
            temporary.write_text(json.dumps(asdict(state)), encoding="utf-8")
            temporary.replace(self._path)
        except OSError as exc:
            if not self._failed:
                log.warning("cannot write %s, `relay status` will be out of date: %s", self._path, exc)
            self._failed = True
        else:
            self._failed = False

    def read(self) -> RelayState | None:
        """None if no relay has run since the PC started, or if the file is from another version."""
        try:
            return RelayState(**json.loads(self._path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return None


def describe(state: RelayState, *, running: bool) -> str:
    lines = []
    if running:
        lines.append(f"relay    running since {_time(state.started_ms)} (pid {state.pid})")
    else:
        lines.append(f"relay    not running{f': {state.stopped}' if state.stopped else ''}; its last state was:")

    link = "connected" if state.connected else "not connected"
    lines.append(f"pin      {state.device_id} ({state.pin}) {link} since {_time(state.link_since_ms)}")
    if not state.connected and state.link_problem:
        lines.append(f"         {state.link_problem}")
    if state.status is None:
        lines.append("         no Status received yet")
    else:
        status = Status.unpack(bytes.fromhex(state.status))
        battery = f"{status.battery_mv / 1000:.2f} V" if status.battery_mv else "unknown"
        lines += [
            f"status   {status.state.name.lower().replace('_', ' ')}, received {_time(state.status_ms)}",
            f"         {status.ready_chunks} of {status.capacity_chunks} chunks waiting, {status.dropped_chunks} lost",
            f"         battery {battery}, firmware {'.'.join(map(str, status.firmware_version))}, "
            f"boot {status.boot_id:08x}, up {_duration(status.uptime_ms)}",
        ]

    lines.append(f"server   {state.server} as {state.relay_id}")
    if state.server_problem:
        lines.append(f"         a chunk is waiting since {_time(state.server_problem_since_ms)}:")
        lines.append(f"         {state.server_problem}")
    if state.last_seq is None:
        lines.append("         no chunk forwarded yet")
    else:
        refused = f", {state.refused} of them refused" if state.refused else ""
        lines.append(f"         {state.settled} chunk(s) forwarded{refused}")
        lines.append(
            f"         last: seq {state.last_seq}, recorded {_time(state.last_start_ms)}, "
            f"forwarded {_time(state.last_settled_ms)}"
        )
    return "\n".join(lines)


def _time(epoch_ms: int) -> str:
    return f"{datetime.fromtimestamp(epoch_ms / 1000):%Y-%m-%d %H:%M:%S}"


def _duration(ms: int) -> str:
    minutes = ms // 60_000
    return f"{minutes // 60} h {minutes % 60:02d} min"
