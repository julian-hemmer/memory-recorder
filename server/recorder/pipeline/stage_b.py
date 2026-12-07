"""Stage B: text only, driven by what is missing in the database (so it is retryable and restartable).
classify (active run) -> summarize + events -> embed."""

from __future__ import annotations

import logging

from sqlalchemy import and_, delete, exists, select
from sqlalchemy.orm import Session

from recorder.config import Settings
from recorder.db import session_scope
from recorder.models import Classification, Event, Segment, TextEmbedding, Utterance
from recorder.pipeline import classify, summarize
from recorder.pipeline.llm import LlmError, Ollama
from recorder.timefmt import to_local

log = logging.getLogger(__name__)
MAX_FAILURES = 3


def redact(db: Session, segment: Segment) -> None:
    """drop_personal: keep only the time range and the type."""
    db.execute(delete(Utterance).where(Utterance.segment_id == segment.id))
    db.execute(delete(Event).where(Event.segment_id == segment.id))
    db.execute(delete(TextEmbedding).where(TextEmbedding.segment_id == segment.id))
    segment.text = ""
    segment.word_count = 0
    segment.summary = None
    segment.facts = None
    segment.redacted = True


class StageB:
    def __init__(self, settings: Settings, llm: Ollama):
        self.settings = settings
        self.llm = llm
        self.failures: dict[tuple[str, int], int] = {}

    def _skip(self, kind: str) -> list[int]:
        return [seg_id for (k, seg_id), n in self.failures.items() if k == kind and n >= MAX_FAILURES] or [-1]

    def _failed(self, kind: str, seg_id: int, exc: Exception) -> None:
        n = self.failures.get((kind, seg_id), 0) + 1
        self.failures[(kind, seg_id)] = n
        log.warning("%s failed for segment %s (%d/%d): %s", kind, seg_id, n, MAX_FAILURES, exc)

    # --- pending queries -------------------------------------------------------------------------------------
    def _pending_classify(self, db: Session, run_id: int, limit: int) -> list[int]:
        done = exists().where(and_(Classification.segment_id == Segment.id, Classification.run_id == run_id))
        return list(db.execute(
            select(Segment.id).where(~done, Segment.redacted.is_(False), Segment.id.not_in(self._skip("classify")))
            .order_by(Segment.start_at).limit(limit)
        ).scalars())

    def _pending_summary(self, db: Session, limit: int) -> list[int]:
        q = select(Segment.id).where(Segment.summary.is_(None), Segment.redacted.is_(False),
                                     Segment.id.not_in(self._skip("summarize")))
        if self.settings.classification.drop_personal:
            q = q.where(Segment.type.is_not(None))  # classify first, so personal segments are never summarized
        return list(db.execute(q.order_by(Segment.start_at).limit(limit)).scalars())

    def _pending_embed(self, db: Session, limit: int) -> list[int]:
        model = self.settings.embeddings.model
        done = exists().where(and_(TextEmbedding.segment_id == Segment.id, TextEmbedding.model == model))
        q = select(Segment.id).where(~done, Segment.redacted.is_(False), Segment.id.not_in(self._skip("embed")))
        if self.settings.classification.drop_personal:
            q = q.where(Segment.type.is_not(None))
        return list(db.execute(q.order_by(Segment.start_at).limit(limit)).scalars())

    def has_work(self) -> bool:
        with session_scope() as db:
            run = classify.ensure_active_run(db, self.settings, warn=False)
            return bool(
                self._pending_classify(db, run.id, 1)
                or self._pending_summary(db, 1)
                or self._pending_embed(db, 1)
            )

    # --- steps -----------------------------------------------------------------------------------------------
    def step(self) -> bool:
        w = self.settings.worker
        n = self.classify_pending(w.classify_batch)
        n += self.summarize_pending(w.summarize_batch)
        n += self.embed_pending(w.embed_batch)
        return n > 0

    def classify_pending(self, limit: int) -> int:
        with session_scope() as db:
            run = classify.ensure_active_run(db, self.settings, warn=False)
            ids = self._pending_classify(db, run.id, limit)
        done = 0
        for seg_id in ids:
            try:
                with session_scope() as db:
                    run = classify.active_run(db)
                    segment = db.get(Segment, seg_id)
                    if run is None or segment is None:
                        continue
                    row = classify.classify_segment(db, self.llm, run, segment, self.settings, update_segment=True)
                    if self.settings.classification.drop_personal and row.type == "personal":
                        redact(db, segment)
                done += 1
            except LlmError as exc:
                self._failed("classify", seg_id, exc)
        return done

    def summarize_pending(self, limit: int) -> int:
        with session_scope() as db:
            ids = self._pending_summary(db, limit)
        cfg = self.settings.llm.summarize
        tz = self.settings.app.timezone
        done = 0
        for seg_id in ids:
            try:
                with session_scope() as db:
                    segment = db.get(Segment, seg_id)
                    if segment is None or segment.summary is not None:
                        continue
                    result = summarize.summarize_text(self.llm, cfg, segment.text, to_local(segment.start_at, tz), tz)
                    segment.importance = result.importance
                    segment.summary = result.summary or "—"
                    segment.facts = result.facts
                    segment.summary_model = cfg.model
                    segment.summary_prompt_hash = summarize.prompt_hash(cfg)
                    db.execute(delete(Event).where(Event.segment_id == seg_id))
                    for ev in result.events:
                        db.add(Event(segment_id=seg_id, what=ev.what, when_text=ev.when_text, when_at=ev.when_at,
                                     has_time=ev.has_time))
                done += 1
            except LlmError as exc:
                self._failed("summarize", seg_id, exc)
        return done

    def embed_pending(self, limit: int) -> int:
        with session_scope() as db:
            ids = self._pending_embed(db, limit)
            texts = {seg_id: txt for seg_id, txt in db.execute(select(Segment.id, Segment.text).where(Segment.id.in_(ids)))}
        if not ids:
            return 0
        model = self.settings.embeddings.model
        try:
            vectors = self.llm.embed(model, [texts[i] or " " for i in ids])
        except LlmError as exc:
            for seg_id in ids:
                self._failed("embed", seg_id, exc)
            return 0
        with session_scope() as db:
            for seg_id, vec in zip(ids, vectors, strict=True):
                db.merge(TextEmbedding(segment_id=seg_id, model=model, vec=vec))
        return len(ids)
