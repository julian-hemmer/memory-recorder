"""The device page: `/devices`, with the mute toggle and "sleep until HH:MM".

Both are plain forms (POST, then back to the page), so they work without JavaScript.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Path, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from ..devices import DeviceInfo, Devices
from .forms import read_form

PRIVATE = {"Cache-Control": "no-store"}
DEVICE_ID = r"^[A-Za-z0-9_-]{1,64}$"
CLOCK = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")
IN_TOUCH_S = 300  # the relay sends a chunk every ~10 s; a few minutes without one means the link is down
LOW_BATTERY_MV = 3500


@dataclass(frozen=True)
class DeviceView:
    """What the template needs to show one pin, worked out once: durations, local times and the state."""

    info: DeviceInfo
    ago: float | None  # seconds since the last contact
    last_seen: datetime | None  # local time
    sleep_until: datetime | None  # local time; None once it has passed

    @classmethod
    def of(cls, info: DeviceInfo, now: datetime, zone: ZoneInfo) -> DeviceView:
        asleep = info.sleep_until is not None and info.sleep_until > now
        return cls(
            info=info,
            ago=None if info.last_seen_at is None else (now - info.last_seen_at).total_seconds(),
            last_seen=None if info.last_seen_at is None else info.last_seen_at.astimezone(zone),
            sleep_until=info.sleep_until.astimezone(zone) if info.sleep_until is not None and asleep else None,
        )

    @property
    def in_touch(self) -> bool:
        return self.ago is not None and self.ago < IN_TOUCH_S

    @property
    def low_battery(self) -> bool:
        return bool(self.info.battery_mv) and (self.info.battery_mv or 0) < LOW_BATTERY_MV


def french_ago(seconds: float) -> str:
    seconds = max(0, round(seconds))
    if seconds < 60:
        return "à l'instant"
    minutes = seconds // 60
    if minutes < 60:
        return f"il y a {minutes} min"
    hours = minutes // 60
    if hours < 48:
        return f"il y a {hours} h"
    return f"il y a {hours // 24} jours"


def volts(millivolts: int | None) -> str:
    if not millivolts:  # None, or 0: the pin does not know
        return "inconnue"
    return f"{millivolts / 1000:.2f} V".replace(".", ",")


def next_occurrence(clock: str, now: datetime) -> datetime | None:
    """The next time the wall clock shows `clock` (HH:MM), at most 24 h from now; None if it is not a time."""
    found = CLOCK.fullmatch(clock)
    if found is None:
        return None
    candidate = datetime.combine(now.date(), time(int(found[1]), int(found[2])), now.tzinfo)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def devices_router(templates: Jinja2Templates, devices: Devices, timezone: str) -> APIRouter:
    router = APIRouter()
    zone = ZoneInfo(timezone)
    templates.env.globals["french_ago"] = french_ago
    templates.env.globals["volts"] = volts

    def now() -> datetime:
        return datetime.now(zone)

    def back() -> Response:
        return RedirectResponse("/devices", 303, headers=PRIVATE)

    @router.get("/devices", response_class=HTMLResponse)
    def devices_page(request: Request) -> Response:
        shown = [DeviceView.of(info, now(), zone) for info in devices.all()]
        return templates.TemplateResponse(request, "devices.html", {"devices": shown}, headers=PRIVATE)

    @router.post("/devices/{device_id}/mute")
    async def mute(request: Request, device_id: Annotated[str, Path(pattern=DEVICE_ID)]) -> Response:
        fields = await read_form(request)
        if fields.get("muted") not in ("0", "1"):
            raise HTTPException(400, "muted must be 0 or 1")
        if not devices.set_muted(device_id, fields["muted"] == "1"):
            raise HTTPException(404, "unknown device")
        return back()

    @router.post("/devices/{device_id}/sleep")
    async def sleep(request: Request, device_id: Annotated[str, Path(pattern=DEVICE_ID)]) -> Response:
        fields = await read_form(request)
        if "cancel" in fields:
            until = None
        else:
            until = next_occurrence(fields.get("until", ""), now())
            if until is None:
                raise HTTPException(400, "until must be a time, HH:MM")
        if not devices.set_sleep_until(device_id, until):
            raise HTTPException(404, "unknown device")
        return back()

    return router
