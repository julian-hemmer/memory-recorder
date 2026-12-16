"""The pages to read a day: `/` and `/conversations/{id}`.

They are always complete pages, so they work without JavaScript; htmx only swaps in their <main> (web/README.md).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Path, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from ..timeline import Timeline

WEEKDAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
MONTHS = (
    "janvier",
    "février",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "août",
    "septembre",
    "octobre",
    "novembre",
    "décembre",
)
MIN_DAY, MAX_DAY = date(2000, 1, 1), date(2099, 12, 31)
BIGINT_MAX = 2**63 - 1
PRIVATE = {"Cache-Control": "no-store"}  # no transcripts in the browser's cache


def french_date(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()]} {'1er' if day.day == 1 else day.day} {MONTHS[day.month - 1]} {day.year}"


def french_duration(start: datetime, end: datetime) -> str:
    minutes = round((end - start).total_seconds() / 60)
    return f"{minutes} min" if minutes else "moins d'une minute"


def parse_day(value: str) -> date | None:
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return day if MIN_DAY <= day <= MAX_DAY else None


def timeline_router(templates: Jinja2Templates, timeline: Timeline, timezone: str) -> APIRouter:
    router = APIRouter(default_response_class=HTMLResponse)
    zone = ZoneInfo(timezone)
    templates.env.filters["french_date"] = french_date
    templates.env.globals["french_duration"] = french_duration

    def today() -> date:
        return datetime.now(zone).date()

    def not_found(request: Request, message: str) -> HTMLResponse:
        return templates.TemplateResponse(request, "not_found.html", {"message": message}, 404, PRIVATE)

    @router.get("/")
    def day_page(request: Request, day: str = "") -> HTMLResponse:
        shown = parse_day(day) if day else today()
        if shown is None:
            return not_found(request, "Cette date n'est pas valide.")
        context = {"timeline": timeline.day(shown), "today": today()}
        return templates.TemplateResponse(request, "day.html", context, headers=PRIVATE)

    @router.get("/conversations/{conversation_id}")
    def conversation_page(request: Request, conversation_id: Annotated[int, Path(ge=1, le=BIGINT_MAX)]) -> HTMLResponse:
        found = timeline.conversation(conversation_id)
        if found is None:
            return not_found(request, "Cette conversation n'existe plus : elle a pu être réunie avec la précédente.")
        conversation, lines = found
        context = {"conversation": conversation, "lines": lines, "today": today()}
        return templates.TemplateResponse(request, "conversation.html", context, headers=PRIVATE)

    return router
