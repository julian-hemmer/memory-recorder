"""The worker process: `python -m recorder.worker`. Transcribes what /ingest receives."""

from __future__ import annotations

import logging
import signal
import threading
from pathlib import Path

from .audio.spool import Spool
from .config import get_settings
from .db import create_db_engine, create_session_factory
from .pipeline.stt import WhisperTranscriber
from .pipeline.transcription import TranscriptionStage, describe

log = logging.getLogger(__name__)

ERROR_PAUSE_S = 10


def run(stage: TranscriptionStage, stop: threading.Event, poll_s: float, error_pause_s: float = ERROR_PAUSE_S) -> None:
    """Work until asked to stop, whatever happens to the database or the model download."""
    while not stop.is_set():
        try:
            stage.stt.load()  # before claiming: a failed download must not use up a window's attempts
            pause_s = 0 if stage.step() else poll_s
        except Exception as error:
            log.error("%s", describe(error))
            pause_s = error_pause_s
        stop.wait(pause_s)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx2").setLevel(logging.WARNING)  # one line per request when the model is checked
    settings = get_settings()
    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())  # finishes the current window first
    engine = create_db_engine(settings.secrets.database_url)
    stage = TranscriptionStage(
        create_session_factory(engine),
        Spool(Path(settings.ingest.spool_dir)),
        WhisperTranscriber(settings.stt),
        settings.window,
    )
    log.info("worker started (profile %s)", settings.profile or "default")
    run(stage, stop, settings.window.poll_s)
    engine.dispose()


if __name__ == "__main__":
    main()
