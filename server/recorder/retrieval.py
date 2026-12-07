"""Hybrid search (pgvector + French full-text, reciprocal-rank fusion) and the /ask answer."""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.orm import Session, selectinload

from recorder.config import Settings
from recorder.models import AskLog, Event, Segment, Utterance
from recorder.pipeline.llm import LlmError, Ollama
from recorder.timefmt import fr_long, fr_short, hm, to_local

log = logging.getLogger(__name__)

TYPE_FR = {"work": "travail", "personal": "personnel", None: "non classé"}

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "citations": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["answer", "citations"],
}


def fts_query(question: str) -> str | None:
    """OR of the question's words; the french config drops stop words and stems the rest."""
    words = [w for w in re.findall(r"[^\W_]+", question.lower()) if len(w) >= 3]
    return " | ".join(dict.fromkeys(words)) or None


def rrf(rankings: list[list[int]], k: int = 60) -> list[tuple[int, float]]:
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, seg_id in enumerate(ranking):
            scores[seg_id] = scores.get(seg_id, 0.0) + 1.0 / (k + rank + 1)
    return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))


def vector_search(db: Session, model: str, vec: list[float], limit: int) -> list[int]:
    rows = db.execute(
        text("""SELECT te.segment_id FROM text_embeddings te JOIN segments s ON s.id = te.segment_id
                WHERE te.model = :model AND NOT s.redacted
                ORDER BY te.vec <=> CAST(:vec AS vector) LIMIT :limit"""),
        {"model": model, "vec": str(vec), "limit": limit},
    )
    return [r[0] for r in rows]


def text_search(db: Session, question: str, limit: int) -> list[int]:
    query = fts_query(question)
    if not query:
        return []
    rows = db.execute(
        text("""SELECT id FROM segments, to_tsquery('french', :q) q
                WHERE tsv @@ q AND NOT redacted ORDER BY ts_rank_cd(tsv, q) DESC LIMIT :limit"""),
        {"q": query, "limit": limit},
    )
    return [r[0] for r in rows]


def hybrid_search(db: Session, llm: Ollama, settings: Settings, question: str, limit: int) -> list[int]:
    n = settings.llm.ask.candidates
    rankings = [text_search(db, question, n)]
    try:
        vec = llm.embed(settings.embeddings.model, [question])[0]
        rankings.insert(0, vector_search(db, settings.embeddings.model, vec, n))
    except LlmError as exc:
        log.warning("vector search unavailable, full-text only: %s", exc)
    return [seg_id for seg_id, _ in rrf(rankings)[:limit]]


def speaker_names(segment: Segment) -> list[str]:
    names = []
    for u in segment.utterances:
        name = u.speaker.name if u.speaker is not None else "?"
        if name not in names:
            names.append(name)
    return names or ["?"]


def segment_block(segment: Segment, tz: str, max_chars: int) -> str:
    start, end = to_local(segment.start_at, tz), to_local(segment.end_at, tz)
    header = (f"[S{segment.id} | {fr_short(start)} {hm(start)}–{hm(end)} | {TYPE_FR[segment.type]} | "
              f"locuteurs : {', '.join(speaker_names(segment))}]")
    lines, used = [header], 0
    for u in segment.utterances:
        speaker = u.speaker.name if u.speaker is not None else "?"
        line = f"[{hm(to_local(u.start_at, tz))}] {speaker} : {u.text}"
        if used + len(line) > max_chars:
            lines.append("[…]")
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines)


def day_bounds(now_local: datetime) -> tuple[datetime, datetime]:
    start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


@dataclass
class Citation:
    segment_id: int
    when: str
    speakers: str
    type: str | None
    day: str  # local date, for the timeline link


@dataclass
class AskResult:
    answer: str
    citations: list[Citation] = field(default_factory=list)
    context_ids: list[int] = field(default_factory=list)
    latency_ms: int = 0
    error: str | None = None
    prompt: str = ""


def build_context(db: Session, llm: Ollama, settings: Settings, question: str, now: datetime) -> tuple[str, list[int]]:
    tz = settings.app.timezone
    cfg = settings.llm.ask
    now_local = to_local(now, tz)
    day_start, day_end = day_bounds(now_local)
    ids: list[int] = []

    events = db.execute(
        select(Event).where(Event.when_at >= day_start, Event.when_at < day_start + timedelta(days=8))
        .order_by(Event.when_at).limit(40)
    ).scalars().all()
    today_events, later_events = [], []
    for ev in events:
        local = to_local(ev.when_at, tz)
        when = hm(local) if ev.has_time else "heure non précisée"
        said = f" (dit : « {ev.when_text} »)" if ev.when_text else ""
        line = f"- {when} — {ev.what}{said} [S{ev.segment_id}]"
        (today_events if local < day_end else later_events).append(
            line if local < day_end else f"- {fr_short(local)} " + line[2:])
        ids.append(ev.segment_id)

    summaries = db.execute(
        select(Segment).where(Segment.start_at >= day_start, Segment.start_at < day_end,
                              Segment.summary.is_not(None), Segment.redacted.is_(False))
        .order_by(Segment.start_at).limit(80)
    ).scalars().all()
    summary_lines = []
    for s in summaries:
        summary_lines.append(f"- [S{s.id}] {hm(to_local(s.start_at, tz))}–{hm(to_local(s.end_at, tz))} "
                             f"{TYPE_FR[s.type]} : {s.summary}")
        ids.append(s.id)

    hit_ids = hybrid_search(db, llm, settings, question, cfg.top_k)
    hits = db.execute(
        select(Segment).where(Segment.id.in_(hit_ids))
        .options(selectinload(Segment.utterances).selectinload(Utterance.speaker))
    ).scalars().all()
    by_id = {s.id: s for s in hits}
    blocks = [segment_block(by_id[i], tz, cfg.max_segment_chars) for i in hit_ids if i in by_id]
    ids.extend(hit_ids)

    parts = [
        f"Maintenant : {fr_long(now_local)} ({tz})",
        "Événements d'aujourd'hui :\n" + ("\n".join(today_events) or "(aucun)"),
        "Événements des 7 prochains jours :\n" + ("\n".join(later_events) or "(aucun)"),
        "Résumé de la journée :\n" + ("\n".join(summary_lines) or "(rien d'enregistré aujourd'hui)"),
        "Extraits trouvés par la recherche :\n\n" + ("\n\n".join(blocks) or "(aucun)"),
        f"Question : {question}",
    ]
    return "\n\n".join(parts), list(dict.fromkeys(ids))


def citation_for(segment: Segment, tz: str) -> Citation:
    start, end = to_local(segment.start_at, tz), to_local(segment.end_at, tz)
    return Citation(segment.id, f"{fr_short(start)} {hm(start)}–{hm(end)}", ", ".join(speaker_names(segment)),
                    segment.type, start.date().isoformat())


def ask(db: Session, llm: Ollama, settings: Settings, question: str, now: datetime,
        now_override: datetime | None = None) -> AskResult:
    cfg = settings.llm.ask
    started = time.monotonic()
    result = AskResult(answer="")
    try:
        prompt, context_ids = build_context(db, llm, settings, question, now)
        result.prompt, result.context_ids = prompt, context_ids
        raw, _ = llm.chat_json(cfg.model, cfg.prompt.strip(), prompt, ANSWER_SCHEMA, temperature=cfg.temperature,
                               num_ctx=cfg.num_ctx, think=cfg.think)
        result.answer = str(raw.get("answer", "")).strip()
        cited = []
        for c in raw.get("citations") or []:
            try:
                cid = int(c)
            except (TypeError, ValueError):
                continue
            if cid in context_ids and cid not in cited:
                cited.append(cid)
        segs = db.execute(
            select(Segment).where(Segment.id.in_(cited))
            .options(selectinload(Segment.utterances).selectinload(Utterance.speaker))
        ).scalars().all()
        by_id = {s.id: s for s in segs}
        result.citations = [citation_for(by_id[c], settings.app.timezone) for c in cited if c in by_id]
    except LlmError as exc:
        result.error = str(exc)
        result.answer = "Le modèle n'a pas pu répondre (voir l'erreur)."
    result.latency_ms = int((time.monotonic() - started) * 1000)
    db.add(AskLog(question=question, answer=result.answer, now_override=now_override,
                  cited_segment_ids=[c.segment_id for c in result.citations], model=cfg.model,
                  latency_ms=result.latency_ms, error=result.error))
    return result
