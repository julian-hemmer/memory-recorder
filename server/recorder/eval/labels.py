"""Carry ground-truth labels over when a WAV is re-ingested with --replace."""

from __future__ import annotations

import logging

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from recorder.models import ClassificationFeedback, Recording, Segment, segment_labels

log = logging.getLogger(__name__)

MIN_OVERLAP = 0.7


def overlap_ratio(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    """Overlap divided by the longer of the two spans."""
    inter = min(a_end, b_end) - max(a_start, b_start)
    longest = max(a_end - a_start, b_end - b_start)
    if inter <= 0 or longest <= 0:
        return 0.0
    return inter / longest


def match_labels(
    old: list[tuple[float, float, str]], new: list[tuple[int, float, float]], min_overlap: float = MIN_OVERLAP
) -> dict[int, str]:
    """old: (start, end, true_type) of labeled segments, relative to the recording start.
    new: (segment_id, start, end). Returns segment_id -> true_type for new segments with a good match."""
    out: dict[int, str] = {}
    for seg_id, n_start, n_end in new:
        best, best_label = 0.0, None
        for o_start, o_end, label in old:
            ratio = overlap_ratio(o_start, o_end, n_start, n_end)
            if ratio > best:
                best, best_label = ratio, label
        if best_label is not None and best >= min_overlap:
            out[seg_id] = best_label
    return out


def _labeled(db: Session, recording: Recording) -> list[tuple[float, float, str]]:
    rows = db.execute(
        select(Segment.start_at, Segment.end_at, segment_labels.c.true_type)
        .join(segment_labels, segment_labels.c.segment_id == Segment.id)
        .where(Segment.recording_id == recording.id)
    ).all()
    t0 = recording.started_at
    return [((s - t0).total_seconds(), (e - t0).total_seconds(), label) for s, e, label in rows]


def carry_over_and_replace(db: Session, new_recording_id: int) -> int:
    """Copy labels from the replaced recording to the new one, then delete the old recording."""
    new_rec = db.get(Recording, new_recording_id)
    if new_rec is None or new_rec.replaces_id is None:
        return 0
    old_rec = db.get(Recording, new_rec.replaces_id)
    if old_rec is None:
        return 0
    old = _labeled(db, old_rec)
    t0 = new_rec.started_at
    new = [
        (seg_id, (s - t0).total_seconds(), (e - t0).total_seconds())
        for seg_id, s, e in db.execute(
            select(Segment.id, Segment.start_at, Segment.end_at).where(Segment.recording_id == new_rec.id)
        ).all()
    ]
    matches = match_labels(old, new)
    for seg_id, label in matches.items():
        db.add(ClassificationFeedback(segment_id=seg_id, true_type=label, carried_over=True))
    if new_rec.scenario is None:
        new_rec.scenario = old_rec.scenario
    new_rec.replaces_id = None
    db.flush()
    db.execute(delete(Recording).where(Recording.id == old_rec.id))
    log.info("recording %s replaced %s: %d/%d labels carried over", new_rec.id, old_rec.id, len(matches), len(old))
    return len(matches)
