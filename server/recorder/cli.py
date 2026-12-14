"""`recorder` command line: reclassify, benchmarks, stats, password hash."""

from __future__ import annotations

import argparse
import getpass
import sys
import time
from pathlib import Path

from sqlalchemy import exists, select

from recorder.config import get_settings


def _llm():
    from recorder.pipeline.llm import Ollama

    s = get_settings()
    return Ollama(s.llm.base_url, s.llm.timeout_s, s.llm.keep_alive)


def print_report(run_id: int) -> None:
    from recorder.db import session_scope
    from recorder.eval import queries
    from recorder.eval.stats import compute

    s = get_settings()
    with session_scope() as db:
        rep = compute(queries.rows_for_run(db, run_id, s.app.timezone), s.classification.target_accuracy)

    def pct(v: float | None) -> str:
        return "—" if v is None else f"{v * 100:.1f}%"

    print(f"run {run_id}: {rep.classified}/{rep.total} segments classified, {rep.overall.n} scored "
          f"({rep.labeled} labeled, {rep.unclear} unclear)")
    print(f"  accuracy {pct(rep.overall.accuracy)} | recall work {pct(rep.recall('work'))} "
          f"personal {pct(rep.recall('personal'))}")
    print(f"  confusion (true→pred): work→personal {rep.confusion['work']['personal']}, "
          f"personal→work {rep.confusion['personal']['work']}")
    for name, g in sorted(rep.scenarios.items()):
        print(f"  scenario {name:9s} n={g.n:4d} accuracy {pct(g.accuracy)}")
    print(f"  recordings ≥ {rep.target * 100:.0f}%: {rep.recordings_ok}/{len(rep.recordings)}")


def cmd_reclassify(args: argparse.Namespace) -> None:
    from recorder.db import session_scope
    from recorder.models import Classification, ClassificationRun, Segment, segment_labels
    from recorder.pipeline import classify

    settings = get_settings()
    llm = _llm()
    prompt = Path(args.prompt_file).read_text(encoding="utf-8").strip() if args.prompt_file else None
    with session_scope() as db:
        if args.resume:
            run = db.get(ClassificationRun, args.resume)
            if run is None:
                sys.exit(f"run {args.resume} not found")
        else:
            run = classify.create_run(db, settings, args.name, model=args.model, prompt=prompt, notes=args.notes)
        run_id, is_active = run.id, run.is_active
        done = exists().where(Classification.segment_id == Segment.id, Classification.run_id == run_id)
        q = select(Segment.id).where(Segment.redacted.is_(False), ~done).order_by(Segment.start_at)
        if args.labeled_only:
            q = q.where(Segment.id.in_(select(segment_labels.c.segment_id)
                                       .where(segment_labels.c.true_type != "unclear")))
        ids = list(db.execute(q).scalars())
    if args.limit:
        ids = ids[: args.limit]
    print(f"run {run_id}: classifying {len(ids)} segments with {run.model} ({run.prompt_hash})")
    started, failed = time.monotonic(), 0
    for n, seg_id in enumerate(ids, 1):
        try:
            with session_scope() as db:
                run = db.get(ClassificationRun, run_id)
                classify.classify_segment(db, llm, run, db.get(Segment, seg_id), settings, update_segment=is_active)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  segment {seg_id}: {exc}", file=sys.stderr)
        if n % 10 == 0 or n == len(ids):
            rate = (time.monotonic() - started) / n
            print(f"  {n}/{len(ids)}  {rate:.1f}s/segment  eta {rate * (len(ids) - n) / 60:.1f} min", flush=True)
    if failed:
        print(f"{failed} segment(s) failed; continue with --resume {run_id}")
    if args.activate:
        with session_scope() as db:
            classify.activate_run(db, run_id)
        print(f"run {run_id} is now active")
    print_report(run_id)


def cmd_stats(args: argparse.Namespace) -> None:
    from recorder.db import session_scope
    from recorder.pipeline import classify

    run_id = args.run
    if run_id is None:
        with session_scope() as db:
            run = classify.active_run(db)
            if run is None:
                sys.exit("no active run")
            run_id = run.id
    print_report(run_id)


def cmd_bench_stt(args: argparse.Namespace) -> None:
    """Raw 16 kHz mono s16le on stdin (or a file), so the audio never lands in the container's filesystem."""
    import numpy as np

    from recorder.pipeline.stt import Transcriber

    settings = get_settings()
    raw = sys.stdin.buffer.read() if args.input == "-" else Path(args.input).read_bytes()
    audio = np.frombuffer(raw[: len(raw) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
    audio = audio[: int(args.seconds * settings.ingest.sample_rate)]
    duration = len(audio) / settings.ingest.sample_rate
    print(f"{duration:.0f}s of audio, device={settings.stt.device} compute={settings.stt.compute_type}")
    for model in args.models.split(","):
        cfg = settings.stt.model_copy(update={"model": model.strip()})
        tr = Transcriber(cfg)
        t0 = time.monotonic()
        tr.load()
        load_s = time.monotonic() - t0
        t0 = time.monotonic()
        sentences, stats = tr.transcribe(audio)
        stt_s = time.monotonic() - t0
        print(f"  {cfg.model:16s} load {load_s:5.1f}s  transcribe {stt_s:6.1f}s  RTF {stt_s / duration:.3f}  "
              f"{len(sentences)} sentences, dropped {stats['dropped']}")
        if args.show:
            print("    " + " ".join(s.text for s in sentences)[:600])
        tr.unload()


def cmd_bench_llm(args: argparse.Namespace) -> None:
    from recorder.db import session_scope
    from recorder.models import Segment
    from recorder.pipeline import classify, summarize
    from recorder.timefmt import to_local

    settings = get_settings()
    llm = _llm()
    with session_scope() as db:
        segs = db.execute(select(Segment).where(Segment.redacted.is_(False), Segment.word_count > 20)
                          .order_by(Segment.id.desc()).limit(args.n)).scalars().all()
        if not segs:
            sys.exit("no segments yet: send a recording first")
        run = classify.run_from_config(settings, "bench")  # not stored
        tz = settings.app.timezone
        for seg in segs:
            local = to_local(seg.start_at, tz)
            pred = classify.classify_text(llm, run, seg.text, None, local)
            summ = summarize.summarize_text(llm, settings.llm.summarize, seg.text, local, tz)
            print(f"  segment {seg.id:5d} {seg.word_count:4d} words | classify {pred.latency_ms / 1000:5.1f}s "
                  f"→ {pred.type} {pred.confidence:.2f} | summarize {summ.latency_ms / 1000:5.1f}s "
                  f"({len(summ.events)} events)")


def cmd_hash_password(args: argparse.Namespace) -> None:
    from recorder.api.auth import hash_password

    pw = getpass.getpass("web password: ")
    if pw != getpass.getpass("again: "):
        sys.exit("passwords differ")
    # Single quotes: Docker Compose would otherwise read the "$" of the argon2 hash as variables.
    print(f"WEB_PASSWORD_HASH='{hash_password(pw)}'")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="recorder")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("reclassify", help="classify stored transcripts with a new run (current config by default)")
    p.add_argument("--name", default="", help="run name, e.g. 'v2 définitions'")
    p.add_argument("--model", help="override llm.classify.model")
    p.add_argument("--prompt-file", help="use this system prompt instead of the config one")
    p.add_argument("--notes")
    p.add_argument("--labeled-only", action="store_true", help="only segments I labeled (faster to compare)")
    p.add_argument("--limit", type=int)
    p.add_argument("--resume", type=int, metavar="RUN_ID", help="finish an interrupted run")
    p.add_argument("--activate", action="store_true", help="make it the active run afterwards")
    p.set_defaults(func=cmd_reclassify)

    p = sub.add_parser("stats", help="print accuracy for a run (default: active)")
    p.add_argument("--run", type=int)
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("bench-stt", help="time Whisper models on raw 16 kHz s16le audio")
    p.add_argument("input", help="'-' for stdin")
    p.add_argument("--models", default="small,medium,large-v3-turbo")
    p.add_argument("--seconds", type=float, default=300)
    p.add_argument("--show", action="store_true", help="print the start of each transcript")
    p.set_defaults(func=cmd_bench_stt)

    p = sub.add_parser("bench-llm", help="time classify + summarize on stored segments")
    p.add_argument("--n", type=int, default=5)
    p.set_defaults(func=cmd_bench_llm)

    p = sub.add_parser("hash-password", help="print an argon2 hash for WEB_PASSWORD_HASH")
    p.set_defaults(func=cmd_hash_password)

    args = parser.parse_args(argv)
    if args.cmd == "reclassify" and not args.name and not args.resume:
        parser.error("reclassify needs --name (or --resume)")
    args.func(args)


if __name__ == "__main__":
    main()
