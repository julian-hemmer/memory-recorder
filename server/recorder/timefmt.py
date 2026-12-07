"""French date formatting without relying on system locales."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

WEEKDAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
          "novembre", "décembre"]
MONTHS_SHORT = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]


def to_local(dt: datetime, tz: str) -> datetime:
    return dt.astimezone(ZoneInfo(tz))


def hm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def fr_long(dt: datetime) -> str:
    """'mardi 8 décembre 2026 à 14:02' (dt already local)."""
    return f"{WEEKDAYS[dt.weekday()]} {dt.day} {MONTHS[dt.month - 1]} {dt.year} à {hm(dt)}"


def fr_short(dt: datetime) -> str:
    """'mar. 8 déc.' (dt already local)."""
    return f"{WEEKDAYS[dt.weekday()][:3]}. {dt.day} {MONTHS_SHORT[dt.month - 1]}"


def fr_day(dt: datetime) -> str:
    """'mardi 8 décembre 2026'."""
    return f"{WEEKDAYS[dt.weekday()]} {dt.day} {MONTHS[dt.month - 1]} {dt.year}"
