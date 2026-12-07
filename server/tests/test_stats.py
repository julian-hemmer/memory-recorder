from recorder.eval.stats import Row, compute, disagreements


def row(i, rec, scenario, pred, true, conf=0.9):
    return Row(i, rec, f"rec{rec}", scenario, pred, conf, true)


def test_report():
    rows = [
        row(1, 1, "work", "work", "work"),
        row(2, 1, "work", "personal", "work", 0.55),
        row(3, 1, "work", "work", "work"),
        row(4, 2, "personal", "personal", "personal"),
        row(5, 2, "personal", "work", "personal", 0.7),
        row(6, 2, "personal", "personal", "unclear"),
        row(7, 2, "personal", "personal", None),
        row(8, 2, "personal", None, "personal"),
    ]
    rep = compute(rows, target=0.9)
    assert (rep.total, rep.classified, rep.labeled, rep.unclear, rep.labeled_unclassified) == (8, 7, 7, 1, 1)
    assert rep.overall.n == 5 and rep.overall.correct == 3
    assert rep.confusion["work"]["personal"] == 1 and rep.confusion["personal"]["work"] == 1
    assert rep.recall("work") == 2 / 3 and rep.precision("work") == 2 / 3
    assert rep.scenarios["work"].accuracy == 2 / 3
    assert [e.segment_id for e in rep.errors] == [2, 5]
    by_rec = {r.recording_id: r for r in rep.recordings}
    assert by_rec[1].majority_ok is True and rep.recordings_ok == 0
    buckets = dict(rep.calibration)
    assert buckets["0.0–0.6"].n == 1 and buckets["0.9–1.0"].n == 3


def test_disagreements():
    a = {1: ("work", 0.9, None), 2: ("personal", 0.8, None), 3: ("work", 0.6, None)}
    b = {1: ("work", 0.9, None), 2: ("work", 0.7, None), 4: ("work", 0.9, None)}
    assert disagreements(a, b) == [2]
