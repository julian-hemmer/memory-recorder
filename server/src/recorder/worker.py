"""The worker process: `python -m recorder.worker`. Turns what /ingest receives into transcribed conversations."""

from __future__ import annotations

import logging
import signal
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from .audio.spool import Spool
from .config import get_settings
from .db import create_db_engine, create_session_factory
from .pipeline.conversations import ConversationStage
from .pipeline.diarization import PyannoteDiarizer
from .pipeline.llm import OllamaClient
from .pipeline.names import NamesStage
from .pipeline.stt import WhisperTranscriber
from .pipeline.transcription import TranscriptionStage, describe

log = logging.getLogger(__name__)

ERROR_PAUSE_S = 10


class Stage(Protocol):
    def step(self) -> bool:
        """Do one unit of work. False when there is nothing to do."""


def run(stages: Sequence[Stage], stop: threading.Event, poll_s: float, error_pause_s: float = ERROR_PAUSE_S) -> None:
    """Work until asked to stop, whatever happens to the database or the model download.

    A stage that fails does not keep the others from working: audio must not pile up in the spool.
    """
    while not stop.is_set():
        worked = failed = False
        for stage in stages:
            try:
                worked |= stage.step()
            except Exception as error:
                log.error("%s", describe(error))
                failed = True
        stop.wait(error_pause_s if failed else 0 if worked else poll_s)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx2").setLevel(logging.WARNING)  # one line per request when the model is checked
    settings = get_settings()
    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())  # finishes the current window first
    engine = create_db_engine(settings.secrets.database_url)
    sessions = create_session_factory(engine)
    transcription = TranscriptionStage(
        sessions,
        Spool(Path(settings.ingest.spool_dir)),
        WhisperTranscriber(settings.stt, settings.gpu.handoff),
        settings.window,
        PyannoteDiarizer(settings.diarization, settings.gpu.handoff) if settings.diarization.enabled else None,
        settings.speakers,
    )
    stages: list[Stage] = [transcription, ConversationStage(sessions, settings.conversation)]
    if settings.speakers.suggest_names and settings.diarization.enabled:  # without voices, a name goes to nobody
        llm = OllamaClient(settings.llm, settings.gpu.handoff)
        stages.append(NamesStage(sessions, llm, settings.conversation, settings.llm.retry_s))
    log.info("worker started (profile %s)", settings.profile or "default")
    run(stages, stop, settings.window.poll_s)
    engine.dispose()


if __name__ == "__main__":
    main()
