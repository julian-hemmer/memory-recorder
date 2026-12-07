"""Worker main loop: Stage A (audio) has priority over Stage B (text)."""

from __future__ import annotations

import logging
import signal
import time

from sqlalchemy import text

from recorder import logs
from recorder.audio.spool import Spool
from recorder.config import get_settings
from recorder.db import get_engine, session_scope
from recorder.pipeline import classify
from recorder.pipeline.gpu import GpuHandoff
from recorder.pipeline.llm import Ollama
from recorder.pipeline.stage_a import StageA
from recorder.pipeline.stage_b import StageB
from recorder.pipeline.stt import Transcriber

log = logging.getLogger("recorder.worker")


def wait_for_db(timeout_s: float = 120) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            with get_engine().connect() as conn:
                conn.execute(text("select 1"))
            return
        except Exception:  # noqa: BLE001
            if time.monotonic() > deadline:
                raise
            time.sleep(2)


def main() -> None:
    logs.setup()
    settings = get_settings()
    log.info("worker starting (profile=%s, stt=%s on %s, llm=%s)", settings.profile or "-", settings.stt.model,
             settings.stt.device, settings.llm.classify.model)
    wait_for_db()
    with session_scope() as db:
        classify.ensure_active_run(db, settings)

    spool = Spool(settings.ingest.spool_dir)
    transcriber = Transcriber(settings.stt)
    llm = Ollama(settings.llm.base_url, settings.llm.timeout_s, settings.llm.keep_alive)
    stage_a = StageA(settings, spool, transcriber)
    stage_b = StageB(settings, llm)
    gpu = GpuHandoff(settings.gpu.handoff, transcriber, llm)

    stopping = False

    def stop(*_: object) -> None:
        nonlocal stopping
        stopping = True
        log.info("stopping after the current item")

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    while not stopping:
        try:
            plans = stage_a.ready_windows()
            if plans:
                gpu.for_stt()
                stage_a.process(plans[0])  # one at a time, then re-plan (new chunks may have arrived)
                continue
            if stage_b.has_work():
                gpu.for_llm()
                if stage_b.step():
                    continue
        except Exception:  # noqa: BLE001 - keep the worker alive (DB restart, Ollama down...)
            log.exception("worker loop error")
            time.sleep(5)
        time.sleep(settings.worker.poll_s)


if __name__ == "__main__":
    main()
