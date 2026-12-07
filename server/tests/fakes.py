"""Stand-ins for Whisper and Ollama, so the whole pipeline runs in tests without models."""

from __future__ import annotations

import hashlib
import re

from recorder.pipeline.stt import Sentence


class FakeTranscriber:
    """Returns one sentence per 10 s of audio, with scripted texts."""

    def __init__(self, texts: list[str]):
        self.texts = texts
        self.calls = 0
        self.loaded = False

    def transcribe(self, audio):
        self.calls += 1
        n = max(1, int(len(audio) / 16000 // 10))
        sentences = [Sentence(i * 10.0 + 0.5, i * 10.0 + 8.0, self.texts[i % len(self.texts)], -0.2, 0.01)
                     for i in range(n)]
        return sentences, {"language": "fr", "audio_s": len(audio) / 16000, "speech_s": n * 7.5, "sentences": n,
                           "dropped": {}}

    def unload(self):
        self.loaded = False


class FakeOllama:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    def chat_json(self, model, system, user, schema, **kw):
        props = schema.get("properties", {})
        if "confidence" in props:
            self.calls.append(("classify", user))
            work = "budget" in user.split("Extrait à classer")[-1].lower()
            return {"rationale": "test", "type": "work" if work else "personal", "confidence": 0.9 if work else 0.55}, 5
        if "importance" in props:
            self.calls.append(("summarize", user))
            events = []
            if "réunion" in user:
                events = [{"what": "réunion budget", "when_text": "cet après-midi à 15 h",
                           "when_iso": "2026-12-08T15:00"}]
            return {"importance": 3, "summary": "résumé", "facts": ["fait"], "events": events}, 5
        if "citations" in props:
            self.calls.append(("ask", user))
            ids = [int(x) for x in re.findall(r"\[S(\d+)", user)]
            return {"answer": "À 15 h.", "citations": ids[:1] + [999999]}, 5
        raise AssertionError(f"unexpected schema {schema}")

    def embed(self, model, texts):
        out = []
        for t in texts:
            digest = hashlib.sha256(t.encode()).digest()
            out.append([b / 255 for b in digest[:8]])
        return out

    def unload_all(self):
        pass

    def loaded_models(self):
        return []
