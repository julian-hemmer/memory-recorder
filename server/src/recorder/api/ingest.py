"""/ingest, for relays: POST one chunk of audio, GET what a muted pin should do (docs/protocol/ingest.md)."""

from __future__ import annotations

import hmac
import logging
import re
import time
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from starlette.datastructures import Headers

from ..audio.codecs import ADPCM_SAMPLES_PER_BLOCK, CODECS, CodecError, n_samples
from ..config import Settings
from ..ingest import ChunkMeta, Contact, Ingestor, SpoolFullError

log = logging.getLogger(__name__)

ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
BOOT_ID = re.compile(r"[0-9a-f]{8}")
DECIMAL = re.compile(r"[0-9]{1,15}")
INT32_MAX = 2**31 - 1
MAX_START_MS = 4_102_444_800_000  # 2100-01-01


class IngestResponse(BaseModel):
    accepted: bool
    dup: bool
    mute: bool
    sleep_s: int | None
    server_time_ms: int


class WantedResponse(BaseModel):
    mute: bool
    sleep_s: int | None
    server_time_ms: int


def bad_request(detail: str) -> HTTPException:
    return HTTPException(400, detail)


def authenticate(headers: Headers, tokens: dict[str, str]) -> str:
    """The relay id, once its token is checked."""
    relay_id = headers.get("x-relay-id", "")
    scheme, _, token = headers.get("authorization", "").partition(" ")
    expected = tokens.get(relay_id)
    if (
        expected is None
        or scheme.lower() != "bearer"
        or not hmac.compare_digest(token.strip().encode(), expected.encode())
    ):
        raise HTTPException(401, "bad token or relay id", headers={"WWW-Authenticate": "Bearer"})
    return relay_id


def matching(headers: Headers, name: str, pattern: re.Pattern[str]) -> str:
    value = headers.get(name)
    if value is None or not pattern.fullmatch(value):
        raise bad_request(f"missing or bad {name}")
    return value


def integer(headers: Headers, name: str, maximum: int, minimum: int = 0) -> int:
    value = int(matching(headers, name, DECIMAL))
    if not minimum <= value <= maximum:
        raise bad_request(f"{name} is out of range")
    return value


def telemetry(headers: Headers, name: str) -> int | None:
    """Optional, so a bad value is ignored: after a 400 the relay would give up the audio."""
    value = headers.get(name)
    if value is None:
        return None
    if not DECIMAL.fullmatch(value) or int(value) > INT32_MAX:
        log.warning("ignoring bad %s", name)
        return None
    return int(value)


def parse_contact(headers: Headers, relay_id: str) -> Contact:
    return Contact(
        relay_id=relay_id,
        device_id=matching(headers, "X-Device-Id", ID),
        battery_mv=telemetry(headers, "X-Battery-Mv"),
        dropped_chunks=telemetry(headers, "X-Dropped-Chunks"),
        buffer_ready=telemetry(headers, "X-Buffer-Ready"),
    )


def parse_meta(headers: Headers, relay_id: str, sample_rate: int) -> ChunkMeta:
    codec = headers.get("x-codec")
    if codec not in CODECS:
        raise bad_request("missing or unknown X-Codec")
    if integer(headers, "X-Sample-Rate", INT32_MAX) != sample_rate:
        raise bad_request(f"X-Sample-Rate must be {sample_rate}")
    return ChunkMeta(
        contact=parse_contact(headers, relay_id),
        boot_id=matching(headers, "X-Boot-Id", BOOT_ID),
        seq=integer(headers, "X-Seq", INT32_MAX),
        starts_at=datetime.fromtimestamp(integer(headers, "X-Start-Ms", MAX_START_MS) / 1000, UTC),
        codec=codec,
        sample_rate=sample_rate,
        n_samples=integer(headers, "X-Samples", INT32_MAX, minimum=1),
        gap_before=headers.get("x-gap-before") == "1",
    )


def check_length(meta: ChunkMeta, n_bytes: int) -> None:
    try:
        in_body = n_samples(meta.codec, n_bytes)
    except CodecError as error:
        raise bad_request(str(error)) from error
    # The pin pads the last ADPCM block when it closes a chunk early; X-Samples does not count the padding.
    padding = ADPCM_SAMPLES_PER_BLOCK - 1 if meta.codec == "ima_adpcm_256" else 0
    if not in_body - padding <= meta.n_samples <= in_body:
        raise bad_request(f"X-Samples is {meta.n_samples} but the body holds {in_body} samples")


async def read_body(request: Request, limit: int) -> bytes:
    """The body, refused as soon as it exceeds the limit (Content-Length may be absent or wrong)."""
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > limit:
            raise HTTPException(413, f"body larger than {limit} bytes")
    return bytes(body)


def ingest_router(settings: Settings, ingestor: Ingestor) -> APIRouter:
    router = APIRouter()

    @router.get("/ingest")
    def wanted(request: Request) -> WantedResponse:
        relay_id = authenticate(request.headers, settings.secrets.relay_tokens)
        result = ingestor.wanted(parse_contact(request.headers, relay_id))
        return WantedResponse(mute=result.mute, sleep_s=result.sleep_s, server_time_ms=time.time_ns() // 1_000_000)

    @router.post("/ingest")
    async def ingest(request: Request) -> IngestResponse:
        relay_id = authenticate(request.headers, settings.secrets.relay_tokens)
        meta = parse_meta(request.headers, relay_id, settings.ingest.sample_rate)
        body = await read_body(request, settings.ingest.max_chunk_bytes)
        check_length(meta, len(body))
        try:
            result = await run_in_threadpool(ingestor.store, meta, body)
        except SpoolFullError as error:
            log.warning("spool full: %s/%s/%d refused", meta.device_id, meta.boot_id, meta.seq)
            raise HTTPException(
                503, "too much audio waiting", headers={"Retry-After": str(settings.ingest.retry_after_s)}
            ) from error
        return IngestResponse(
            accepted=result.accepted,
            dup=result.dup,
            mute=result.mute,
            sleep_s=result.sleep_s,
            server_time_ms=time.time_ns() // 1_000_000,
        )

    return router
