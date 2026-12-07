"""Classification accuracy against my labels. Pure functions over plain rows (unit-tested)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

TYPES = ("work", "personal")
BUCKETS = ((0.0, 0.6), (0.6, 0.8), (0.8, 0.9), (0.9, 1.01))


@dataclass
class Row:
    segment_id: int
    recording_id: int
    recording_label: str
    scenario: str | None
    predicted: str | None  # None = not classified by this run
    confidence: float | None
    true: str | None  # None = not labeled; 'unclear' = excluded
    rationale: str | None = None
    text: str = ""
    start_label: str = ""


@dataclass
class Group:
    n: int = 0
    correct: int = 0
    work_as_personal: int = 0
    personal_as_work: int = 0

    @property
    def accuracy(self) -> float | None:
        return self.correct / self.n if self.n else None

    def add(self, true: str, pred: str) -> None:
        self.n += 1
        if true == pred:
            self.correct += 1
        elif true == "work":
            self.work_as_personal += 1
        else:
            self.personal_as_work += 1


@dataclass
class RecordingResult:
    recording_id: int
    label: str
    scenario: str | None
    group: Group
    majority_true: str | None
    majority_pred: str | None

    @property
    def majority_ok(self) -> bool | None:
        if self.majority_true is None:
            return None
        return self.majority_true == self.majority_pred


@dataclass
class Report:
    total: int = 0
    classified: int = 0
    labeled: int = 0
    unclear: int = 0
    labeled_unclassified: int = 0
    overall: Group = field(default_factory=Group)
    confusion: dict[str, dict[str, int]] = field(default_factory=lambda: {t: {p: 0 for p in TYPES} for t in TYPES})
    scenarios: dict[str, Group] = field(default_factory=dict)
    recordings: list[RecordingResult] = field(default_factory=list)
    calibration: list[tuple[str, Group]] = field(default_factory=list)
    errors: list[Row] = field(default_factory=list)

    def recall(self, t: str) -> float | None:
        n = sum(self.confusion[t].values())
        return self.confusion[t][t] / n if n else None

    def precision(self, t: str) -> float | None:
        n = sum(self.confusion[x][t] for x in TYPES)
        return self.confusion[t][t] / n if n else None

    @property
    def recordings_ok(self) -> int:
        return sum(1 for r in self.recordings if r.group.n and r.group.accuracy >= self.target)

    target: float = 0.9


def _majority(values: list[str]) -> str | None:
    if not values:
        return None
    w, p = values.count("work"), values.count("personal")
    if w == p:
        return "tie"
    return "work" if w > p else "personal"


def compute(rows: list[Row], target: float = 0.9) -> Report:
    rep = Report(target=target)
    per_rec: dict[int, list[Row]] = defaultdict(list)
    buckets = {b: Group() for b in BUCKETS}
    for row in rows:
        rep.total += 1
        if row.predicted:
            rep.classified += 1
        if row.true is None:
            continue
        rep.labeled += 1
        if row.true == "unclear":
            rep.unclear += 1
            continue
        if not row.predicted:
            rep.labeled_unclassified += 1
            continue
        rep.overall.add(row.true, row.predicted)
        rep.confusion[row.true][row.predicted] += 1
        rep.scenarios.setdefault(row.scenario or "untagged", Group()).add(row.true, row.predicted)
        per_rec[row.recording_id].append(row)
        conf = row.confidence if row.confidence is not None else 0.0
        for lo, hi in BUCKETS:
            if lo <= conf < hi:
                buckets[(lo, hi)].add(row.true, row.predicted)
                break
        if row.true != row.predicted:
            rep.errors.append(row)
    for rec_id, rec_rows in per_rec.items():
        group = Group()
        for r in rec_rows:
            group.add(r.true, r.predicted)
        rep.recordings.append(RecordingResult(
            rec_id, rec_rows[0].recording_label, rec_rows[0].scenario, group,
            _majority([r.true for r in rec_rows]), _majority([r.predicted for r in rec_rows]),
        ))
    rep.recordings.sort(key=lambda r: r.recording_id)
    rep.calibration = [(f"{lo:.1f}–{min(hi, 1.0):.1f}", g) for (lo, hi), g in buckets.items()]
    return rep


def disagreements(a: dict[int, tuple[str, float, str | None]], b: dict[int, tuple[str, float, str | None]]) -> list[int]:
    """Segment ids where two runs predicted different types."""
    return sorted(seg for seg in a.keys() & b.keys() if a[seg][0] != b[seg][0])
