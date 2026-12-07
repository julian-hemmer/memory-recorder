"""8 GB VRAM: Whisper and the LLM take turns on the GPU when gpu.handoff is on."""

from __future__ import annotations

import logging

from recorder.pipeline.llm import LlmError, Ollama
from recorder.pipeline.stt import Transcriber

log = logging.getLogger(__name__)


class GpuHandoff:
    def __init__(self, enabled: bool, transcriber: Transcriber, llm: Ollama):
        self.enabled = enabled
        self.transcriber = transcriber
        self.llm = llm
        self.owner: str | None = None

    def for_stt(self) -> None:
        if self.enabled and self.owner != "stt":
            try:
                self.llm.unload_all()
            except LlmError as exc:
                log.warning("could not unload ollama models: %s", exc)
            self.owner = "stt"

    def for_llm(self) -> None:
        if self.enabled and self.owner != "llm":
            self.transcriber.unload()
            self.owner = "llm"
