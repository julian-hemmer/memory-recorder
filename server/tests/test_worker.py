from __future__ import annotations

import logging
import threading
from typing import cast

import pytest
from sqlalchemy.exc import IntegrityError

from recorder.pipeline.transcription import TranscriptionStage
from recorder.worker import run


class FakeStage:
    """Fails, then works, then has nothing to do and stops the loop."""

    def __init__(self, stop: threading.Event) -> None:
        self.stt = self
        self.stop = stop
        self.steps = 0

    def load(self) -> None:
        pass

    def step(self) -> bool:
        self.steps += 1
        if self.steps == 1:
            raise IntegrityError("INSERT …", {"text": "un secret"}, ValueError("un secret"))
        if self.steps == 3:
            self.stop.set()
            return False
        return True


def test_the_loop_survives_errors_without_logging_what_was_said(caplog: pytest.LogCaptureFixture) -> None:
    stop = threading.Event()
    stage = FakeStage(stop)
    with caplog.at_level(logging.INFO):
        run(cast(TranscriptionStage, stage), stop, poll_s=0, error_pause_s=0)
    assert stage.steps == 3
    assert "ValueError" in caplog.text
    assert "secret" not in caplog.text
