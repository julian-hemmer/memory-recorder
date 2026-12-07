"""Database side of the evaluation: build stats rows for a run."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from recorder.eval.stats import Row
from recorder.timefmt import fr_short, hm, to_local

ROWS_SQL = text("""
    SELECT s.id, s.recording_id, coalesce(r.label, 'recording ' || r.id) AS rec_label, r.scenario,
           c.type AS predicted, c.type_confidence AS confidence, c.rationale, l.true_type, s.text, s.start_at
    FROM segments s
    JOIN recordings r ON r.id = s.recording_id
    LEFT JOIN classifications c ON c.segment_id = s.id AND c.run_id = :run
    LEFT JOIN segment_labels l ON l.segment_id = s.id
    WHERE NOT s.redacted
    ORDER BY s.start_at
""")


def rows_for_run(db: Session, run_id: int, tz: str) -> list[Row]:
    out = []
    for r in db.execute(ROWS_SQL, {"run": run_id}):
        local = to_local(r.start_at, tz)
        out.append(Row(r.id, r.recording_id, r.rec_label, r.scenario, r.predicted, r.confidence, r.true_type,
                       r.rationale, r.text, f"{fr_short(local)} {hm(local)}"))
    return out


def predictions(db: Session, run_id: int) -> dict[int, tuple[str, float, str | None]]:
    return {
        r.segment_id: (r.type, r.type_confidence, r.rationale)
        for r in db.execute(text("SELECT segment_id, type, type_confidence, rationale FROM classifications "
                                 "WHERE run_id = :run"), {"run": run_id})
    }
