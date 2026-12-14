"""Whole pipeline with fake Whisper/Ollama: ingest -> windows -> segments -> classify/summarize/embed -> stats,
ask, feedback, reclassify runs, label carry-over, deletions."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from fakes import FakeOllama, FakeTranscriber

PARIS = ZoneInfo("Europe/Paris")
START = datetime(2026, 12, 8, 10, 0, tzinfo=PARIS)
TEXTS = ["On fait le point sur le budget du projet.", "La réunion budget est cet après-midi à 15 h.",
         "Et sinon, ce week-end on part à la montagne."]


def send_file(client, minutes: int, boot="f1", sha="cd" * 32, replace=False, scenario="mixed"):
    for seq in range(minutes):
        h = {"Authorization": "Bearer tok-pc", "X-Device-Id": "pc-wav", "X-Boot-Id": boot, "X-Seq": str(seq),
             "X-Start-Ms": str(int(START.timestamp() * 1000) + seq * 60_000), "X-Codec": "pcm_s16le",
             "X-Source-Sha256": sha, "X-Scenario": scenario, "X-Recording-Label": "test.m4a"}
        if seq == minutes - 1:
            h["X-Final"] = "1"
        if replace:
            h["X-Replace"] = "1"
        assert client.post("/ingest", content=b"\x00\x01" * 16000 * 60, headers=h).status_code == 200


def run_worker(settings, transcriber, llm):
    from recorder.audio.spool import Spool
    from recorder.pipeline.stage_a import StageA
    from recorder.pipeline.stage_b import StageB

    stage_a = StageA(settings, Spool(settings.ingest.spool_dir), transcriber)
    for plan in stage_a.ready_windows():
        assert stage_a.process(plan) is not None
    stage_b = StageB(settings, llm)
    while stage_b.has_work():
        assert stage_b.step()


@pytest.fixture
def client(env):
    from recorder.api.main import create_app

    with TestClient(create_app()) as c:
        c.post("/login", data={"password": "secret"})
        yield c


def test_full_pipeline(client, env):
    from recorder import retrieval
    from recorder.config import get_settings
    from recorder.db import session_scope
    from recorder.eval import queries
    from recorder.eval.stats import compute
    from recorder.models import Event, Recording, Segment, TextEmbedding, Utterance, Window
    from recorder.pipeline import classify

    settings = get_settings()
    send_file(client, minutes=7)  # 7 min: one 5-min window + one final window
    assert len(list((env / "spool").rglob("*.bin"))) == 7
    llm = FakeOllama()
    run_worker(settings, FakeTranscriber(TEXTS), llm)
    assert list((env / "spool").rglob("*.bin")) == []  # audio gone once transcribed

    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(Window).where(Window.status == "done")) == 2
        segs = db.execute(select(Segment).order_by(Segment.start_at)).scalars().all()
        assert segs and all(s.type in ("work", "personal") and s.summary for s in segs)
        assert segs[0].start_at == START.replace(second=0) + (segs[0].start_at - START)  # sanity: timezone-aware
        assert db.scalar(select(func.count()).select_from(TextEmbedding)) == len(segs)
        assert db.scalar(select(func.count()).select_from(Utterance)) == 42  # 6 sentences/min
        ev = db.execute(select(Event)).scalars().first()
        assert ev.when_at == datetime(2026, 12, 8, 15, 0, tzinfo=PARIS)
        seg_ids = [s.id for s in segs]
        run = classify.active_run(db)

    # timeline + feedback via the web app
    page = client.get("/?day=2026-12-08")
    assert page.status_code == 200 and "réunion budget" in page.text
    r = client.post(f"/segments/{seg_ids[0]}/feedback", data={"true_type": "work"})
    assert r.status_code == 200 and "vérité" in r.text
    client.post(f"/segments/{seg_ids[1]}/feedback", data={"true_type": "personal"})
    client.post(f"/segments/{seg_ids[1]}/feedback", data={"true_type": "unclear"})  # latest label wins
    assert client.get(f"/segments/{seg_ids[0]}/transcript").status_code == 200
    todo = client.get("/?day=2026-12-08&todo=1").text
    assert f'id="seg-{seg_ids[0]}"' not in todo and f'id="seg-{seg_ids[1]}"' not in todo
    assert f"2 / {len(seg_ids)} segments étiquetés" in todo and "labeling.js" in todo
    stats = client.get("/stats")
    assert stats.status_code == 200 and "Matrice de confusion" in stats.text

    with session_scope() as db:
        rep = compute(queries.rows_for_run(db, run.id, "Europe/Paris"))
        assert rep.labeled == 2 and rep.unclear == 1 and rep.overall.n == 1

    # a second run on stored transcripts, compared and activated
    with session_scope() as db:
        run2 = classify.create_run(db, settings, "v2")
        for seg_id in seg_ids:
            classify.classify_segment(db, llm, run2, db.get(Segment, seg_id), settings, update_segment=False)
        run2_id = run2.id
    assert client.get(f"/runs/compare?a={run.id}&b={run2_id}").status_code == 200
    assert client.post(f"/runs/{run2_id}/activate", follow_redirects=False).status_code == 303
    with session_scope() as db:
        assert classify.active_run(db).id == run2_id
        assert db.get(Segment, seg_ids[0]).classification_id is not None
    assert "v2" in client.get("/runs").text

    # ask: cites a context segment, drops the made-up id
    with session_scope() as db:
        res = retrieval.ask(db, llm, settings, "À quelle heure est la réunion ?", START.replace(hour=12))
    assert res.answer == "À 15 h." and len(res.citations) == 1 and res.citations[0].day == "2026-12-08"
    prompt = res.prompt
    assert "Événements d'aujourd'hui :\n- 15:00 — réunion budget" in prompt

    # re-ingest with --replace: labels carried over, old recording removed
    send_file(client, minutes=7, boot="f2", replace=True)
    run_worker(settings, FakeTranscriber(TEXTS), llm)
    with session_scope() as db:
        recs = db.execute(select(Recording)).scalars().all()
        assert len(recs) == 1 and recs[0].boot_id == "f2" and recs[0].scenario == "mixed"
        rep = compute(queries.rows_for_run(db, run2_id, "Europe/Paris"))
        assert rep.labeled == 2  # both labels found a new segment

    # deletions
    with session_scope() as db:
        seg = db.execute(select(Segment).order_by(Segment.start_at)).scalars().first()
    assert client.post(f"/segments/{seg.id}/delete").status_code == 200
    r = client.post("/settings/delete-range", data={"start": "2026-12-08T09:00", "end": "2026-12-08T12:00"})
    assert r.status_code == 200 and "segment(s)" in r.text
    client.post("/settings/delete-range/confirm", data={"start": "2026-12-08T09:00", "end": "2026-12-08T12:00"})
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(Segment)) == 0
        assert db.scalar(select(func.count()).select_from(Utterance)) == 0
        assert db.scalar(select(func.count()).select_from(Event)) == 0


def test_drop_personal_redacts(client, env, monkeypatch):
    from recorder.config import get_settings
    from recorder.db import session_scope
    from recorder.models import Segment, Utterance

    monkeypatch.setenv("RECORDER__CLASSIFICATION__DROP_PERSONAL", "true")
    get_settings.cache_clear()
    settings = get_settings()
    send_file(client, minutes=1)
    run_worker(settings, FakeTranscriber(["Ce week-end on part à la montagne."]), FakeOllama())
    with session_scope() as db:
        seg = db.execute(select(Segment)).scalars().one()
        assert seg.type == "personal" and seg.redacted and seg.text == "" and seg.summary is None
        assert db.scalar(select(func.count()).select_from(Utterance)) == 0
