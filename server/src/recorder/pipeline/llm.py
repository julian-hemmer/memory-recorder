"""The language model, through Ollama's HTTP API (`llm.base_url`), with the standard library only.

Answers are JSON that follows a schema (Ollama's structured outputs), at temperature 0. The model is pulled the first
time it is missing.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import Any

from ..config import LlmCfg

log = logging.getLogger(__name__)


class LlmError(Exception):
    """Ollama could not answer: not started, model missing, out of memory. Worth trying again later."""


class LlmAnswerError(LlmError):
    """Ollama answered, but not as asked. The same question would likely get the same answer."""


class OllamaClient:
    def __init__(self, cfg: LlmCfg, handoff: bool = False) -> None:
        self.cfg = cfg
        self.keep_alive = "0" if handoff else cfg.keep_alive  # handoff: leave the GPU to Whisper and pyannote
        self._ready = False

    def chat_json(self, system: str, user: str, schema: dict[str, Any]) -> Any:
        """The model's answer to `user`, parsed: it follows `schema`."""
        self._ensure_model()
        answer = self._post(
            "/api/chat",
            {
                "model": self.cfg.model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "format": schema,
                "stream": False,
                "think": False,  # Qwen 3.5 thinks first by default: slower, and not needed to find names
                "keep_alive": self.keep_alive,
                "options": {
                    "temperature": 0,
                    "num_ctx": self.cfg.context_tokens,
                    "num_predict": self.cfg.answer_tokens,
                },
            },
        )
        if answer.get("done_reason") == "length":
            raise LlmAnswerError(f"{self.cfg.model} answered more than {self.cfg.answer_tokens} tokens")
        try:
            return json.loads(answer["message"]["content"])
        except (KeyError, TypeError, json.JSONDecodeError) as error:
            raise LlmAnswerError(f"{self.cfg.model} did not answer in JSON: {error}") from error

    def _ensure_model(self) -> None:
        if self._ready:
            return
        try:
            self._post("/api/show", {"model": self.cfg.model})
        except LlmError as error:
            if "404" not in str(error):
                raise
            log.info("pulling %s into Ollama, once (several GB)", self.cfg.model)
            self._post("/api/pull", {"model": self.cfg.model, "stream": False})
        self._ready = True

    def _post(self, path: str, body: dict[str, Any]) -> Any:
        request = urllib.request.Request(
            self.cfg.base_url.rstrip("/") + path,
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.cfg.timeout_s) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            with error:  # holds the connection
                detail = error.read(500).decode("utf-8", "replace")
            raise LlmError(f"Ollama {path}: HTTP {error.code} {detail}") from error
        except (OSError, json.JSONDecodeError) as error:
            raise LlmError(f"Ollama at {self.cfg.base_url} {path}: {error}") from error
