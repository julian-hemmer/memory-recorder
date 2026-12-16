"""Client side of the ingest protocol (docs/protocol/ingest.md): POST each chunk until the server has settled it.

`Forwarder` is a `ChunkSink` for `PinSession`: it returns once the chunk may be ACKed to the pin, waits while the
server is unreachable or behind, and raises `Unauthorized` when the server refuses this relay. The chunk stays on the
pin until it returns.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime

import httpx

from .protocol import MAX_SLEEP_S, Chunk, ChunkFlags, Status
from .session import DownloadedChunk, PinCommands

log = logging.getLogger(__name__)


class Unauthorized(Exception):
    """401: wrong token or relay id. Retrying would not help; the chunks stay on the pin."""


class _Retry(Exception):
    """The chunk is not settled: send it again, after `delay_s` if the server chose one."""

    def __init__(self, reason: str, delay_s: float | None = None) -> None:
        super().__init__(reason)
        self.delay_s = delay_s


def ingest_headers(
    chunk: Chunk, *, relay_id: str, device_id: str, start_epoch_ms: int, status: Status | None = None
) -> dict[str, str]:
    """Everything but Authorization. `status` adds the pin's telemetry."""
    header = chunk.header
    headers = {
        "Content-Type": "application/octet-stream",
        "X-Relay-Id": relay_id,
        "X-Device-Id": device_id,
        "X-Boot-Id": f"{header.boot_id:08x}",
        "X-Seq": str(header.seq),
        "X-Start-Ms": str(start_epoch_ms),
        "X-Codec": header.codec.ingest_name,
        "X-Sample-Rate": str(header.sample_rate),
        "X-Samples": str(header.n_samples),
    }
    if header.flags & ChunkFlags.GAP_BEFORE:
        headers["X-Gap-Before"] = "1"
    if status is not None:
        headers["X-Dropped-Chunks"] = str(status.dropped_chunks)
        headers["X-Buffer-Ready"] = str(status.ready_chunks)
        if status.battery_mv:  # 0 = unknown
            headers["X-Battery-Mv"] = str(status.battery_mv)
    return headers


class Forwarder:
    def __init__(
        self,
        client: httpx.AsyncClient,
        server_url: str,
        *,
        relay_id: str,
        token: str,
        first_backoff_s: float = 1.0,
        max_backoff_s: float = 60.0,
        max_retry_after_s: float = 600.0,
        on_retry: Callable[[str], None] = lambda _: None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client = client
        self._url = server_url.rstrip("/") + "/ingest"
        self._relay_id = relay_id
        self._token = token
        self._first_backoff_s = first_backoff_s
        self._max_backoff_s = max_backoff_s
        self._max_retry_after_s = max_retry_after_s
        self._on_retry = on_retry  # called with the reason, before each wait
        self._sleep = sleep

    async def __call__(self, item: DownloadedChunk) -> PinCommands | None:
        return await self.forward(
            item.chunk, device_id=item.device_id, start_epoch_ms=item.start_epoch_ms, status=item.status
        )

    async def forward(
        self, chunk: Chunk, *, device_id: str, start_epoch_ms: int, status: Status | None = None
    ) -> PinCommands | None:
        """Returns once the server has settled the chunk, with what it wants from the pin (None if it refused it)."""
        headers = ingest_headers(
            chunk, relay_id=self._relay_id, device_id=device_id, start_epoch_ms=start_epoch_ms, status=status
        )
        headers["Authorization"] = f"Bearer {self._token}"
        header = chunk.header
        when = datetime.fromtimestamp(start_epoch_ms / 1000)
        name = (
            f"{device_id} boot {header.boot_id:08x} seq {header.seq} "
            f"({when:%Y-%m-%d %H:%M:%S}, {header.n_samples / header.sample_rate:.1f} s)"
        )
        backoff_s = self._first_backoff_s
        while True:
            try:
                return await self._post(name, headers, chunk.payload)
            except _Retry as retry:
                delay_s = retry.delay_s
                if delay_s is None:
                    delay_s = backoff_s
                    backoff_s = min(backoff_s * 2, self._max_backoff_s)
                log.warning("%s: %s, retrying in %g s", name, retry, delay_s)
                self._on_retry(str(retry))
            await self._sleep(delay_s)

    async def _post(self, name: str, headers: dict[str, str], payload: bytes) -> PinCommands | None:
        try:
            response = await self._client.post(self._url, headers=headers, content=payload)
        except httpx.RequestError as exc:
            raise _Retry(f"server unreachable ({type(exc).__name__}: {exc})") from exc
        code = response.status_code
        if code == 200:
            return self._accepted(name, response)
        if code in (400, 413):
            log.error("%s: refused for good (%d): %s", name, code, response.text[:200])
            return None
        if code == 401:
            raise Unauthorized(f"the server refused relay {self._relay_id!r}: check its id and token")
        # 503, other 5xx, and anything the protocol does not define (a proxy, a wrong URL…): never lose audio for it
        raise _Retry(f"server answered {code}", self._retry_after(response) if code == 503 else None)

    def _accepted(self, name: str, response: httpx.Response) -> PinCommands:
        """Checked strictly: a captive portal also answers 200, and an ACK frees the only copy of the audio."""
        try:
            answer = response.json()
        except ValueError:
            answer = None
        if not isinstance(answer, dict) or not isinstance(answer.get("accepted"), bool):
            raise _Retry("the 200 answer is not from /ingest")
        outcome = "duplicate" if answer.get("dup") is True else "stored" if answer["accepted"] else "discarded (muted)"
        log.info("%s: %s", name, outcome)
        mute, sleep_s = answer.get("mute"), answer.get("sleep_s")
        return PinCommands(
            mute=mute if isinstance(mute, bool) else None,
            sleep_s=min(sleep_s, MAX_SLEEP_S) if type(sleep_s) is int and sleep_s >= 1 else None,
        )

    def _retry_after(self, response: httpx.Response) -> float | None:
        value = response.headers.get("Retry-After", "")
        if not (value.isascii() and value.isdigit()):
            return None
        return min(max(float(value), 1.0), self._max_retry_after_s)
