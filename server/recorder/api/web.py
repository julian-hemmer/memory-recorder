"""Server-rendered web app (Jinja2 + HTMX)."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session, selectinload

from recorder import retrieval
from recorder.api.auth import check_password, require_user
from recorder.config import get_settings
from recorder.db import get_session
from recorder.eval import queries
from recorder.eval.stats import compute, disagreements
from recorder.models import (
    LABELS,
    SCENARIOS,
    Classification,
    ClassificationFeedback,
    ClassificationRun,
    Device,
    Event,
    Recording,
    Segment,
    Utterance,
    Window,
)
from recorder.pipeline import classify
from recorder.pipeline.llm import Ollama
from recorder.timefmt import fr_day, fr_short, hm, to_local

router = APIRouter()
templates: Jinja2Templates | None = None
Auth = Depends(require_user)


def init_templates(directory: Path) -> None:
    global templates
    templates = Jinja2Templates(directory=str(directory))
    tz = get_settings().app.timezone
    env = templates.env
    env.filters["hm"] = lambda dt: hm(to_local(dt, tz)) if dt else ""
    env.filters["frshort"] = lambda dt: fr_short(to_local(dt, tz)) if dt else ""
    env.filters["local"] = lambda dt: to_local(dt, tz).strftime("%Y-%m-%d %H:%M") if dt else ""
    env.filters["pct"] = lambda v: "—" if v is None else f"{v * 100:.1f} %"
    env.globals["TYPE_FR"] = retrieval.TYPE_FR
    env.globals["settings"] = get_settings()


def render(request: Request, name: str, **ctx: object) -> HTMLResponse:
    return templates.TemplateResponse(request, name, ctx)


def tz() -> ZoneInfo:
    return ZoneInfo(get_settings().app.timezone)


def latest_labels(db: Session, segment_ids: list[int]) -> dict[int, str]:
    if not segment_ids:
        return {}
    rows = db.execute(text("SELECT segment_id, true_type FROM segment_labels WHERE segment_id = ANY(:ids)"),
                      {"ids": segment_ids})
    return {r.segment_id: r.true_type for r in rows}


def llm_client() -> Ollama:
    s = get_settings()
    return Ollama(s.llm.base_url, s.llm.timeout_s, s.llm.keep_alive)


# --- login -------------------------------------------------------------------------------------------------------
@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request) -> HTMLResponse:
    return render(request, "login.html", error=None)


@router.post("/login")
async def login(request: Request, password: str = Form(...)) -> Response:
    if check_password(get_settings().secrets.web_password_hash, password):
        request.session["user"] = "me"
        return RedirectResponse("/", status_code=303)
    await asyncio.sleep(1)
    return render(request, "login.html", error="Mot de passe incorrect.")


@router.post("/logout")
def logout(request: Request) -> Response:
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# --- timeline ----------------------------------------------------------------------------------------------------
@router.get("/", response_class=HTMLResponse, dependencies=[Auth])
def timeline(request: Request, day: str | None = None, type: str = "all", todo: int = 0,
             db: Session = Depends(get_session)):
    zone = tz()
    today = datetime.now(zone).date()
    try:
        the_day = date.fromisoformat(day) if day else today
    except ValueError:
        the_day = today
    start = datetime.combine(the_day, datetime.min.time(), zone)
    end = start + timedelta(days=1)
    q = select(Segment).where(Segment.start_at >= start, Segment.start_at < end).order_by(Segment.start_at)
    if type in ("work", "personal"):
        q = q.where(Segment.type == type)
    segments = db.execute(q.options(selectinload(Segment.events))).scalars().all()
    labels = latest_labels(db, [s.id for s in segments])
    progress = (sum(1 for s in segments if s.id in labels), len(segments))
    if todo:
        segments = [s for s in segments if s.id not in labels]
    events = db.execute(
        select(Event).where(Event.when_at >= start, Event.when_at < end).order_by(Event.when_at)
    ).scalars().all()
    recent_days = db.execute(text("""
        SELECT (start_at AT TIME ZONE :tz)::date AS d, count(*) AS n FROM segments
        GROUP BY 1 ORDER BY 1 DESC LIMIT 14"""), {"tz": get_settings().app.timezone}).all()
    run = classify.active_run(db)
    pending = db.execute(select(func.count()).select_from(Window).where(Window.status == "processing")).scalar_one()
    return render(request, "timeline.html", segments=segments, labels=labels, events=events, day=the_day,
                  day_label=fr_day(start), prev_day=the_day - timedelta(days=1), next_day=the_day + timedelta(days=1),
                  type=type, todo=todo, progress=progress, recent_days=recent_days, run=run, pending=pending)


def _card(request: Request, db: Session, segment_id: int) -> HTMLResponse:
    segment = db.get(Segment, segment_id)
    if segment is None:
        return HTMLResponse("")
    return render(request, "_segment.html", s=segment, label=latest_labels(db, [segment_id]).get(segment_id))


@router.get("/segments/{segment_id}", response_class=HTMLResponse, dependencies=[Auth])
def segment_card(request: Request, segment_id: int, db: Session = Depends(get_session)):
    if request.headers.get("hx-request"):
        return _card(request, db, segment_id)
    segment = db.get(Segment, segment_id)
    if segment is None:
        raise HTTPException(404)
    return render(request, "segment.html", s=segment, label=latest_labels(db, [segment_id]).get(segment_id))


@router.get("/segments/{segment_id}/transcript", response_class=HTMLResponse, dependencies=[Auth])
def transcript(request: Request, segment_id: int, db: Session = Depends(get_session)):
    segment = db.get(Segment, segment_id)
    if segment is None:
        raise HTTPException(404)
    utterances = db.execute(
        select(Utterance).where(Utterance.segment_id == segment_id).order_by(Utterance.start_at)
        .options(selectinload(Utterance.speaker))
    ).scalars().all()
    classification = db.get(Classification, segment.classification_id) if segment.classification_id else None
    return render(request, "_transcript.html", s=segment, utterances=utterances, classification=classification)


@router.post("/segments/{segment_id}/feedback", response_class=HTMLResponse, dependencies=[Auth])
def feedback(request: Request, segment_id: int, true_type: str = Form(...), db: Session = Depends(get_session)):
    if true_type not in LABELS:
        raise HTTPException(400, "bad label")
    segment = db.get(Segment, segment_id)
    if segment is None:
        raise HTTPException(404)
    run = classify.active_run(db)
    db.add(ClassificationFeedback(segment_id=segment_id, predicted_type=segment.type,
                                  run_id=run.id if run else None, true_type=true_type))
    db.flush()
    return _card(request, db, segment_id)


@router.post("/segments/{segment_id}/delete", response_class=HTMLResponse, dependencies=[Auth])
def delete_segment(segment_id: int, db: Session = Depends(get_session)):
    db.execute(delete(Segment).where(Segment.id == segment_id))
    return HTMLResponse("")


# --- recordings --------------------------------------------------------------------------------------------------
@router.get("/recordings", response_class=HTMLResponse, dependencies=[Auth])
def recordings(request: Request, db: Session = Depends(get_session)):
    rows = db.execute(text("""
        SELECT r.*,
          (SELECT count(*) FROM segments s WHERE s.recording_id = r.id) AS n_segments,
          (SELECT count(*) FROM segments s WHERE s.recording_id = r.id AND s.type IS NOT NULL) AS n_classified,
          (SELECT count(*) FROM segments s JOIN segment_labels l ON l.segment_id = s.id
             WHERE s.recording_id = r.id) AS n_labeled,
          (SELECT count(*) FROM windows w WHERE w.recording_id = r.id AND w.status = 'done') AS w_done,
          (SELECT count(*) FROM windows w WHERE w.recording_id = r.id AND w.status = 'processing') AS w_processing,
          (SELECT count(*) FROM windows w WHERE w.recording_id = r.id AND w.status = 'failed') AS w_failed,
          (SELECT string_agg(DISTINCT w.error, ' | ') FROM windows w
             WHERE w.recording_id = r.id AND w.status = 'failed') AS errors,
          (SELECT round(avg((w.timings->>'rtf')::numeric), 3) FROM windows w
             WHERE w.recording_id = r.id AND w.status = 'done') AS rtf
        FROM recordings r ORDER BY r.started_at DESC NULLS LAST, r.id DESC LIMIT 200
    """)).all()
    return render(request, "recordings.html", rows=rows, scenarios=SCENARIOS)


@router.post("/recordings/{recording_id}/scenario", response_class=HTMLResponse, dependencies=[Auth])
def set_scenario(recording_id: int, scenario: str = Form(""), db: Session = Depends(get_session)):
    rec = db.get(Recording, recording_id)
    if rec is None:
        raise HTTPException(404)
    rec.scenario = scenario if scenario in SCENARIOS else None
    return HTMLResponse('<small class="ok">enregistré</small>')


@router.post("/recordings/{recording_id}/delete", response_class=HTMLResponse, dependencies=[Auth])
def delete_recording(recording_id: int, db: Session = Depends(get_session)):
    db.execute(delete(Recording).where(Recording.id == recording_id))
    return HTMLResponse("")


# --- stats & runs ------------------------------------------------------------------------------------------------
@router.get("/stats", response_class=HTMLResponse, dependencies=[Auth])
def stats(request: Request, run: int | None = None, db: Session = Depends(get_session)):
    s = get_settings()
    runs = db.execute(select(ClassificationRun).order_by(ClassificationRun.id.desc())).scalars().all()
    current = next((r for r in runs if r.id == run), None) or next((r for r in runs if r.is_active), None)
    report = compute(queries.rows_for_run(db, current.id, s.app.timezone), s.classification.target_accuracy) \
        if current else None
    return render(request, "stats.html", runs=runs, run=current, r=report)


@router.get("/runs", response_class=HTMLResponse, dependencies=[Auth])
def runs_page(request: Request, db: Session = Depends(get_session)):
    s = get_settings()
    runs = db.execute(select(ClassificationRun).order_by(ClassificationRun.id.desc())).scalars().all()
    reports = {r.id: compute(queries.rows_for_run(db, r.id, s.app.timezone), s.classification.target_accuracy)
               for r in runs}
    return render(request, "runs.html", runs=runs, reports=reports)


@router.post("/runs/{run_id}/activate", dependencies=[Auth])
def activate(run_id: int, db: Session = Depends(get_session)):
    if db.get(ClassificationRun, run_id) is None:
        raise HTTPException(404)
    classify.activate_run(db, run_id)
    return RedirectResponse("/runs", status_code=303)


@router.get("/runs/compare", response_class=HTMLResponse, dependencies=[Auth])
def compare(request: Request, a: int, b: int, db: Session = Depends(get_session)):
    run_a, run_b = db.get(ClassificationRun, a), db.get(ClassificationRun, b)
    if run_a is None or run_b is None:
        raise HTTPException(404)
    pa, pb = queries.predictions(db, a), queries.predictions(db, b)
    ids = disagreements(pa, pb)
    segs = {x.id: x for x in db.execute(select(Segment).where(Segment.id.in_(ids))).scalars()}
    labels = latest_labels(db, ids)
    rows = [(segs[i], pa[i], pb[i], labels.get(i)) for i in ids if i in segs]
    both = len(pa.keys() & pb.keys())
    return render(request, "compare.html", a=run_a, b=run_b, rows=rows, both=both)


# --- ask & search ------------------------------------------------------------------------------------------------
@router.get("/ask", response_class=HTMLResponse, dependencies=[Auth])
def ask_page(request: Request, db: Session = Depends(get_session)):
    history = db.execute(text("SELECT * FROM ask_log ORDER BY id DESC LIMIT 20")).all()
    return render(request, "ask.html", history=history)


@router.post("/ask", response_class=HTMLResponse, dependencies=[Auth])
def ask(request: Request, question: str = Form(...), now: str = Form(""), db: Session = Depends(get_session)):
    question = question.strip()
    if not question:
        return HTMLResponse("")
    override = None
    if now.strip():
        try:
            override = datetime.fromisoformat(now.strip())
        except ValueError:
            raise HTTPException(400, "bad 'now' (use YYYY-MM-DDTHH:MM)") from None
        if override.tzinfo is None:
            override = override.replace(tzinfo=tz())
    result = retrieval.ask(db, llm_client(), get_settings(), question, override or datetime.now(UTC), override)
    return render(request, "_answer.html", q=question, res=result, now=override)


@router.get("/search", response_class=HTMLResponse, dependencies=[Auth])
def search(request: Request, q: str = "", db: Session = Depends(get_session)):
    segments, labels = [], {}
    if q.strip():
        ids = retrieval.hybrid_search(db, llm_client(), get_settings(), q.strip(), 30)
        by_id = {s.id: s for s in db.execute(select(Segment).where(Segment.id.in_(ids))).scalars()}
        segments = [by_id[i] for i in ids if i in by_id]
        labels = latest_labels(db, ids)
    return render(request, "search.html", q=q, segments=segments, labels=labels)


# --- settings: device control, deletions -------------------------------------------------------------------------
@router.get("/settings", response_class=HTMLResponse, dependencies=[Auth])
def settings_page(request: Request, db: Session = Depends(get_session)):
    devices = db.execute(select(Device).order_by(Device.id)).scalars().all()
    return render(request, "settings.html", devices=devices, now=datetime.now(UTC))


@router.post("/devices/{device_id}/mute", dependencies=[Auth])
def mute(device_id: str, muted: str = Form(...), db: Session = Depends(get_session)):
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(404)
    device.muted = muted == "1"
    return RedirectResponse("/settings", status_code=303)


@router.post("/devices/{device_id}/sleep", dependencies=[Auth])
def sleep(device_id: str, until: str = Form(""), db: Session = Depends(get_session)):
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(404)
    if until.strip():
        zone = tz()
        hh, mm = (int(x) for x in until.split(":"))
        now_local = datetime.now(zone)
        target = now_local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if target <= now_local:
            target += timedelta(days=1)
        device.sleep_until = target
    else:
        device.sleep_until = None
    return RedirectResponse("/settings", status_code=303)


def _range(start: str, end: str) -> tuple[datetime, datetime]:
    zone = tz()
    try:
        a = datetime.fromisoformat(start).replace(tzinfo=zone)
        b = datetime.fromisoformat(end).replace(tzinfo=zone)
    except ValueError:
        raise HTTPException(400, "bad date") from None
    if b <= a:
        raise HTTPException(400, "end must be after start")
    return a, b


@router.post("/settings/delete-range", response_class=HTMLResponse, dependencies=[Auth])
def delete_range_preview(request: Request, start: str = Form(...), end: str = Form(...),
                         db: Session = Depends(get_session)):
    a, b = _range(start, end)
    n_seg = db.execute(select(func.count()).select_from(Segment)
                       .where(Segment.start_at >= a, Segment.start_at < b)).scalar_one()
    n_utt = db.execute(select(func.count()).select_from(Utterance)
                       .where(Utterance.start_at >= a, Utterance.start_at < b)).scalar_one()
    return render(request, "_delete_preview.html", start=start, end=end, a=a, b=b, n_seg=n_seg, n_utt=n_utt)


@router.post("/settings/delete-range/confirm", response_class=HTMLResponse, dependencies=[Auth])
def delete_range(start: str = Form(...), end: str = Form(...), db: Session = Depends(get_session)):
    a, b = _range(start, end)
    n = db.execute(delete(Segment).where(Segment.start_at >= a, Segment.start_at < b)).rowcount
    db.execute(delete(Utterance).where(Utterance.start_at >= a, Utterance.start_at < b))
    db.execute(delete(Window).where(Window.start_at >= a, Window.end_at <= b))
    return HTMLResponse(f'<p class="ok">{n} segments supprimés.</p>')
