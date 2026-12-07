"""Work/personal classification and classification runs."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from recorder.config import ClassifyCfg, Settings
from recorder.models import Classification, ClassificationRun, Segment
from recorder.pipeline.llm import LlmError, Ollama
from recorder.timefmt import WEEKDAYS, hm, to_local

log = logging.getLogger(__name__)

SCHEMA = {
    "type": "object",
    "properties": {
        "rationale": {"type": "string"},
        "type": {"type": "string", "enum": ["work", "personal"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
    "required": ["rationale", "type", "confidence"],
}

RUN_PARAM_KEYS = ("temperature", "num_ctx", "think", "context_chars", "context_max_gap_s", "include_time_hint")


def render_prompt(cfg: ClassifyCfg) -> str:
    prompt = cfg.prompt.strip()
    if cfg.few_shot:
        lines = ["", "Exemples :"]
        for ex in cfg.few_shot:
            answer = {"rationale": ex.rationale, "type": ex.type, "confidence": 0.9}
            lines += ["", f"Extrait : {ex.text.strip()}", f"Réponse : {json.dumps(answer, ensure_ascii=False)}"]
        prompt += "\n" + "\n".join(lines)
    return prompt


def run_params(cfg: ClassifyCfg) -> dict:
    return {k: getattr(cfg, k) for k in RUN_PARAM_KEYS}


def prompt_hash(model: str, prompt: str, params: dict) -> str:
    blob = json.dumps({"model": model, "prompt": prompt, "params": params}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()[:12]


def build_user_message(text_: str, previous: str | None, start_local: datetime | None, params: dict) -> str:
    parts = []
    if params.get("include_time_hint") and start_local is not None:
        parts.append(f"Moment : {WEEKDAYS[start_local.weekday()]} {hm(start_local)}")
    if previous:
        tail = previous[-int(params.get("context_chars", 600)):]
        parts.append(f"Contexte précédent (à ne pas classer) :\n…{tail}")
    parts.append(f"Extrait à classer :\n{text_}")
    return "\n\n".join(parts)


@dataclass
class Prediction:
    type: str
    confidence: float
    rationale: str
    raw: dict
    latency_ms: int


def classify_text(
    llm: Ollama, run: ClassificationRun, text_: str, previous: str | None, start_local: datetime | None
) -> Prediction:
    params = run.params
    raw, latency = llm.chat_json(
        run.model,
        run.prompt,
        build_user_message(text_, previous, start_local, params),
        SCHEMA,
        temperature=params.get("temperature", 0),
        num_ctx=params.get("num_ctx", 4096),
        think=params.get("think", False),
    )
    kind = raw.get("type")
    if kind not in ("work", "personal"):
        raise LlmError(f"bad type {kind!r}")
    try:
        confidence = min(1.0, max(0.0, float(raw.get("confidence", 0.5))))
    except (TypeError, ValueError):
        confidence = 0.5
    return Prediction(kind, confidence, str(raw.get("rationale", ""))[:1000], raw, latency)


def previous_text(db: Session, segment: Segment, max_gap_s: float) -> str | None:
    row = db.execute(
        select(Segment.text, Segment.end_at)
        .where(Segment.recording_id == segment.recording_id, Segment.start_at < segment.start_at,
               Segment.redacted.is_(False))
        .order_by(Segment.start_at.desc())
        .limit(1)
    ).first()
    if row is None or (segment.start_at - row.end_at).total_seconds() > max_gap_s:
        return None
    return row.text


def classify_segment(db: Session, llm: Ollama, run: ClassificationRun, segment: Segment, settings: Settings,
                     update_segment: bool) -> Classification:
    prev = previous_text(db, segment, run.params.get("context_max_gap_s", 300))
    pred = classify_text(llm, run, segment.text, prev, to_local(segment.start_at, settings.app.timezone))
    row = Classification(
        run_id=run.id,
        segment_id=segment.id,
        type=pred.type,
        type_confidence=pred.confidence,
        rationale=pred.rationale,
        raw=pred.raw,
        latency_ms=pred.latency_ms,
    )
    db.add(row)
    db.flush()
    if update_segment:
        segment.type = pred.type
        segment.type_confidence = pred.confidence
        segment.classification_id = row.id
    return row


def active_run(db: Session) -> ClassificationRun | None:
    return db.execute(select(ClassificationRun).where(ClassificationRun.is_active.is_(True))).scalar_one_or_none()


def run_from_config(settings: Settings, name: str, model: str | None = None, prompt: str | None = None,
                    notes: str | None = None) -> ClassificationRun:
    """A run built from the current config (not stored)."""
    cfg = settings.llm.classify
    model = model or cfg.model
    prompt = prompt if prompt is not None else render_prompt(cfg)
    params = run_params(cfg)
    return ClassificationRun(name=name, model=model, prompt=prompt, params=params,
                             prompt_hash=prompt_hash(model, prompt, params), notes=notes)


def create_run(db: Session, settings: Settings, name: str, model: str | None = None, prompt: str | None = None,
               notes: str | None = None) -> ClassificationRun:
    run = run_from_config(settings, name, model, prompt, notes)
    db.add(run)
    db.flush()
    return run


def activate_run(db: Session, run_id: int) -> None:
    """Make a run the active one and copy its predictions onto segments (timeline badges, filters)."""
    db.execute(update(ClassificationRun).where(ClassificationRun.is_active.is_(True)).values(is_active=False))
    db.flush()
    db.execute(update(ClassificationRun).where(ClassificationRun.id == run_id).values(is_active=True))
    db.execute(text("""
        UPDATE segments s SET type = c.type, type_confidence = c.type_confidence, classification_id = c.id
        FROM classifications c WHERE c.segment_id = s.id AND c.run_id = :run
    """), {"run": run_id})
    db.execute(text("""
        UPDATE segments s SET type = NULL, type_confidence = NULL, classification_id = NULL
        WHERE NOT EXISTS (SELECT 1 FROM classifications c WHERE c.segment_id = s.id AND c.run_id = :run)
    """), {"run": run_id})


def ensure_active_run(db: Session, settings: Settings, warn: bool = True) -> ClassificationRun:
    run = active_run(db)
    if run is None:
        run = create_run(db, settings, "initial")
        activate_run(db, run.id)
        log.info("created initial classification run %s (%s)", run.id, run.prompt_hash)
        return run
    cfg = settings.llm.classify
    current = prompt_hash(cfg.model, render_prompt(cfg), run_params(cfg))
    if warn and current != run.prompt_hash:
        log.warning(
            "classify config (%s) differs from the active run %s (%s); new segments still use the active run. "
            "Apply it with: recorder reclassify --name <name> --activate", current, run.id, run.prompt_hash)
    return run
