"""Minimal Ollama client: structured JSON chat, embeddings, unloading (GPU handoff)."""

from __future__ import annotations

import json
import logging
import time

import httpx

log = logging.getLogger(__name__)


class LlmError(RuntimeError):
    pass


class Ollama:
    def __init__(self, base_url: str, timeout_s: float = 300, keep_alive: str = "30m"):
        self.base_url = base_url.rstrip("/")
        self.keep_alive = keep_alive
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout_s)

    def _post(self, path: str, payload: dict) -> dict:
        try:
            resp = self._client.post(path, json=payload)
        except httpx.HTTPError as exc:
            raise LlmError(f"ollama {path}: {exc}") from exc
        if resp.status_code != 200:
            raise LlmError(f"ollama {path} HTTP {resp.status_code}: {resp.text[:500]}")
        return resp.json()

    def chat_json(
        self,
        model: str,
        system: str,
        user: str,
        schema: dict,
        temperature: float = 0.0,
        num_ctx: int = 4096,
        think: bool | None = False,
        retries: int = 1,
    ) -> tuple[dict, int]:
        """Returns (parsed JSON, latency in ms). The system prompt goes first so Ollama can reuse its cache."""
        payload: dict = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "format": schema,
            "options": {"temperature": temperature, "num_ctx": num_ctx},
            "keep_alive": self.keep_alive,
        }
        if think is not None:
            payload["think"] = think
        last_error: Exception | None = None
        for _ in range(retries + 1):
            started = time.monotonic()
            data = self._post("/api/chat", payload)
            latency_ms = int((time.monotonic() - started) * 1000)
            content = data.get("message", {}).get("content", "")
            try:
                parsed = json.loads(content)
            except json.JSONDecodeError as exc:
                last_error = exc
                log.warning("invalid JSON from %s: %r", model, content[:200])
                continue
            if isinstance(parsed, dict):
                return parsed, latency_ms
            last_error = LlmError(f"expected a JSON object, got {type(parsed).__name__}")
        raise LlmError(f"no valid JSON from {model}: {last_error}")

    def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        data = self._post("/api/embed", {"model": model, "input": texts, "keep_alive": self.keep_alive})
        embeddings = data.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != len(texts):
            raise LlmError("unexpected /api/embed response")
        return embeddings

    def loaded_models(self) -> list[str]:
        try:
            resp = self._client.get("/api/ps")
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise LlmError(f"ollama /api/ps: {exc}") from exc
        return [m["name"] for m in resp.json().get("models", [])]

    def unload_all(self) -> None:
        for name in self.loaded_models():
            self._post("/api/generate", {"model": name, "keep_alive": 0})
            log.info("ollama unloaded %s", name)

    def available(self) -> list[str]:
        resp = self._client.get("/api/tags")
        resp.raise_for_status()
        return [m["name"] for m in resp.json().get("models", [])]
