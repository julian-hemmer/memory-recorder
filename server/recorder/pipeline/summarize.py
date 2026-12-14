"""Summary, facts and dated events for a segment."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from recorder.config import SummarizeCfg
from recorder.pipeline.llm import Ollama
from recorder.timefmt import fr_long

SCHEMA = {
    "type": "object",
    "properties": {
        "importance": {"type": "integer", "minimum": 1, "maximum": 5},
        "summary": {"type": "string"},
        "facts": {"type": "array", "items": {"type": "string"}},
        "events": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "what": {"type": "string"},
                    "when_text": {"type": "string"},
                    "when_iso": {"type": "string"},
                },
                "required": ["what", "when_text", "when_iso"],
            },
        },
    },
    "required": ["importance", "summary", "facts", "events"],
}


@dataclass
class ParsedEvent:
    what: str
    when_text: str | None
    when_at: datetime | None
    has_time: bool


@dataclass
class Summary:
    importance: int
    summary: str
    facts: list[str]
    events: list[ParsedEvent]
    latency_ms: int


def prompt_hash(cfg: SummarizeCfg) -> str:
    return hashlib.sha256(f"{cfg.model}\n{cfg.prompt}".encode()).hexdigest()[:12]


def build_user_message(text_: str, start_local: datetime, tz: str) -> str:
    return f"Date de l'enregistrement : {fr_long(start_local)} ({tz})\n\nTranscription :\n{text_}"


def parse_when(value: str, tz: str) -> tuple[datetime | None, bool]:
    """ISO date or datetime -> (aware datetime, has_time), in the app timezone.

    People say wall-clock times ("vingt heures"), so the time the model wrote is kept as local time and any
    offset it added ("Z", "+02:00") is dropped: models often get the offset wrong (summer time in December).
    """
    value = (value or "").strip()
    if not value:
        return None, False
    zone = ZoneInfo(tz)
    try:
        if len(value) == 10:
            return datetime.combine(date.fromisoformat(value), time(0, 0), zone), False
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None, False
    return parsed.replace(tzinfo=zone), True


def parse_summary(raw: dict, tz: str, latency_ms: int) -> Summary:
    try:
        importance = int(raw.get("importance", 1))
    except (TypeError, ValueError):
        importance = 1
    events = []
    for item in raw.get("events") or []:
        if not isinstance(item, dict) or not str(item.get("what", "")).strip():
            continue
        when_at, has_time = parse_when(str(item.get("when_iso") or ""), tz)
        events.append(ParsedEvent(str(item["what"]).strip(), str(item.get("when_text") or "").strip() or None,
                                  when_at, has_time))
    facts = [str(f).strip() for f in raw.get("facts") or [] if str(f).strip()]
    return Summary(min(5, max(1, importance)), str(raw.get("summary", "")).strip(), facts, events, latency_ms)


def summarize_text(llm: Ollama, cfg: SummarizeCfg, text_: str, start_local: datetime, tz: str) -> Summary:
    raw, latency = llm.chat_json(cfg.model, cfg.prompt.strip(), build_user_message(text_, start_local, tz), SCHEMA,
                                 temperature=cfg.temperature, num_ctx=cfg.num_ctx, think=cfg.think)
    return parse_summary(raw, tz, latency)
