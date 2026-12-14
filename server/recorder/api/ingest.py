"""POST /ingest — see docs/protocol.md. The audio body only ever goes to the tmpfs spool."""

from __future__ import annotations

import hmac
import logging
import math
import time
from collections import OrderedDict
from datetime import UTC, datetime
from threading import Lock

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from recorder.audio import codecs
from recorder.audio.spool import ID_RE, ChunkMeta, Spool
from recorder.config import Settings, get_settings
from recorder.db import session_scope
from recorder.models import SCENARIOS, Device, Recording

log = logging.getLogger(__name__)
router = APIRouter()


class IngestResponse(BaseModel):
    mute: bool
    sleep_s: int | None
    upload_interval_s: int
    server_time_ms: int
    dup: bool = False
    accepted: bool = True


class _SeenChunks:
    """Recently accepted (device, boot, seq), so retries are acknowledged without double-processing."""

    def __init__(self, maxlen: int = 50_000):
        self._seen: OrderedDict[tuple[str, str, int], None] = OrderedDict()
        self._lock = Lock()
        self._maxlen = maxlen

    def check_and_add(self, key: tuple[str, str, int]) -> bool:
        with self._lock:
            if key in self._seen:
                return True
            self._seen[key] = None
            if len(self._seen) > self._maxlen:
                self._seen.popitem(last=False)
            return False

    def forget(self, key: tuple[str, str, int]) -> None:
        with self._lock:
            self._seen.pop(key, None)


_seen = _SeenChunks()


def _int_header(request: Request, name: str, default: int | None = None, minimum: int | None = 0) -> int | None:
    raw = request.headers.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise HTTPException(400, f"{name} must be an integer") from None
    if minimum is not None and value < minimum:
        raise HTTPException(400, f"{name} must be >= {minimum}")
    return value


def authenticate(request: Request, settings: Settings) -> str:
    device_id = request.headers.get("x-device-id", "")
    auth = request.headers.get("authorization", "")
    expected = settings.secrets.device_tokens.get(device_id)
    if not expected or not auth.startswith("Bearer ") or not hmac.compare_digest(auth[7:].encode(), expected.encode()):
        raise HTTPException(401, "bad device token")
    return device_id


async def _read_body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(413, "chunk too large")
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > limit:
            raise HTTPException(413, "chunk too large")
    return bytes(body)


@router.post("/ingest", response_model=IngestResponse)
async def ingest(request: Request) -> IngestResponse:
    settings = get_settings()
    device_id = authenticate(request, settings)
    boot_id = request.headers.get("x-boot-id", "")
    if not ID_RE.match(boot_id):
        raise HTTPException(400, "X-Boot-Id must match [A-Za-z0-9_-]{1,64}")
    seq = _int_header(request, "x-seq")
    if seq is None:
        raise HTTPException(400, "X-Seq is required")
    codec = request.headers.get("x-codec", "pcm_s16le")
    if codec not in codecs.CODECS:
        raise HTTPException(400, f"X-Codec must be one of {codecs.CODECS}")
    sample_rate = _int_header(request, "x-sample-rate", settings.ingest.sample_rate)
    if sample_rate != settings.ingest.sample_rate:
        raise HTTPException(400, f"X-Sample-Rate must be {settings.ingest.sample_rate}")
    scenario = request.headers.get("x-scenario") or None
    if scenario is not None and scenario not in SCENARIOS:
        raise HTTPException(400, f"X-Scenario must be one of {SCENARIOS}")

    body = await _read_body(request, settings.ingest.max_chunk_bytes)
    try:
        n_samples = codecs.n_samples(codec, len(body))
    except codecs.CodecError as exc:
        raise HTTPException(400, str(exc)) from None
    final = request.headers.get("x-final", "") in ("1", "true")

    fields = dict(
        device_id=device_id,
        boot_id=boot_id,
        seq=seq,
        codec=codec,
        sample_rate=sample_rate,
        n_samples=n_samples,
        body=body,
        final=final,
        poll=n_samples == 0 and not final,  # empty body: just ask for mute/sleep state
        start_ms=_int_header(request, "x-start-ms", 0),
        battery_mv=_int_header(request, "x-battery-mv"),
        rssi=_int_header(request, "x-rssi", minimum=None),
        dropped=_int_header(request, "x-dropped-chunks"),
        label=request.headers.get("x-recording-label") or None,
        scenario=scenario,
        sha256=request.headers.get("x-source-sha256") or None,
        replace=request.headers.get("x-replace", "") in ("1", "true"),
    )
    return await run_in_threadpool(_handle, settings, fields)


def _handle(settings: Settings, f: dict) -> IngestResponse:
    now = datetime.now(UTC)
    now_ms = int(time.time() * 1000)
    key = (f["device_id"], f["boot_id"], f["seq"])

    with session_scope() as db:
        stmt = insert(Device).values(
            id=f["device_id"],
            last_seen_at=now,
            last_battery_mv=f["battery_mv"],
            last_rssi=f["rssi"],
            last_dropped_chunks=f["dropped"],
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[Device.id],
            set_={
                "last_seen_at": now,
                "last_battery_mv": func.coalesce(stmt.excluded.last_battery_mv, Device.last_battery_mv),
                "last_rssi": func.coalesce(stmt.excluded.last_rssi, Device.last_rssi),
                "last_dropped_chunks": func.coalesce(stmt.excluded.last_dropped_chunks, Device.last_dropped_chunks),
            },
        )
        db.execute(stmt)
        device = db.get(Device, f["device_id"], with_for_update=True)
        sleep_s = None
        if device.sleep_until is not None:
            remaining = (device.sleep_until - now).total_seconds()
            sleep_s = math.ceil(remaining) if remaining > 0 else None
            device.sleep_until = None  # one-shot: delivered with this response
        response = IngestResponse(
            mute=device.muted,
            sleep_s=sleep_s,
            upload_interval_s=settings.ingest.upload_interval_s,
            server_time_ms=now_ms,
        )
        if device.muted:
            # belt and braces: the device should not send while muted, but if it does the audio is dropped
            response.accepted = False
            return response
        if f["poll"]:
            return response

        spool = Spool(settings.ingest.spool_dir)
        if _seen.check_and_add(key) or spool.exists(*key):
            response.dup = True
            return response

        if spool.total_bytes() + len(f["body"]) > settings.ingest.spool_max_bytes:
            # the worker is behind (e.g. a whole day sent at once): ask the sender to retry later
            _seen.forget(key)
            raise HTTPException(503, "spool busy: retry later", headers={"Retry-After": "30"})

        duration_ms = round(f["n_samples"] * 1000 / f["sample_rate"])
        start_ms = f["start_ms"] or (now_ms - duration_ms)
        start_at = datetime.fromtimestamp(start_ms / 1000, UTC)
        end_at = datetime.fromtimestamp((start_ms + duration_ms) / 1000, UTC)

        rec_stmt = insert(Recording).values(
            device_id=f["device_id"],
            boot_id=f["boot_id"],
            source="wav" if f["sha256"] else "device",
            label=f["label"],
            scenario=f["scenario"],
            source_sha256=f["sha256"],
            started_at=start_at,
            ended_at=end_at,
            final_received=f["final"],
        )
        rec_stmt = rec_stmt.on_conflict_do_update(
            constraint="uq_recordings_device_boot",
            set_={
                "started_at": func.least(Recording.started_at, rec_stmt.excluded.started_at),
                "ended_at": func.greatest(Recording.ended_at, rec_stmt.excluded.ended_at),
                "final_received": Recording.final_received | rec_stmt.excluded.final_received,
            },
        ).returning(Recording.id)
        recording_id = db.execute(rec_stmt).scalar_one()

        if f["replace"] and f["sha256"]:
            recording = db.get(Recording, recording_id)
            if recording.replaces_id is None:
                recording.replaces_id = db.execute(
                    select(Recording.id)
                    .where(Recording.source_sha256 == f["sha256"], Recording.id != recording_id)
                    .order_by(Recording.id.desc())
                    .limit(1)
                ).scalar_one_or_none()

        meta = ChunkMeta(
            device_id=f["device_id"],
            boot_id=f["boot_id"],
            seq=f["seq"],
            recording_id=recording_id,
            codec=f["codec"],
            sample_rate=f["sample_rate"],
            n_samples=f["n_samples"],
            n_bytes=len(f["body"]),
            start_ms=start_ms,
            received_ms=now_ms,
            final=f["final"],
        )
    # written after the commit, so a spooled chunk always points at an existing recording
    try:
        spool.write(meta, f["body"])
    except OSError as exc:
        _seen.forget(key)
        log.error("spool write failed: %s", exc)
        raise HTTPException(507, "spool full or unavailable") from None
    return response
