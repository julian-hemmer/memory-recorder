from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from recorder.config import SttCfg
from recorder.pipeline.stt import Sentence, WhisperTranscriber, Word, drop_reason

CFG = SttCfg(
    max_no_speech_prob=0.6, min_avg_logprob=-1.0, hallucination_blocklist=["Merci d'avoir regardé", "Amara.org"]
)


def sentence(text: str = "On se voit jeudi.", logprob: float = -0.3, no_speech: float = 0.1) -> Sentence:
    return Sentence(text, 0, 1, avg_logprob=logprob, no_speech_prob=no_speech)


@pytest.mark.parametrize(
    ("candidate", "reason"),
    [
        (sentence(), None),
        (sentence(" "), "empty"),
        (sentence(no_speech=0.7), "no_speech"),
        (sentence(logprob=-1.2), "low_logprob"),
        (sentence("MERCI D'AVOIR REGARDÉ cette vidéo !"), "blocklist"),
        (sentence("Merci d\N{RIGHT SINGLE QUOTATION MARK}avoir regardé"), "blocklist"),
        (sentence("Sous-titres par la communauté d'amara.org"), "blocklist"),
        (sentence("Merci d'avoir appelé."), None),
    ],
)
def test_drop_reason(candidate: Sentence, reason: str | None) -> None:
    assert drop_reason(candidate, CFG) == reason


class FakeModel:
    def __init__(self) -> None:
        self.options: dict[str, Any] = {}
        self.on_gpu = True
        self.model = self  # faster-whisper keeps the CTranslate2 model there

    def load_model(self) -> None:
        self.on_gpu = True

    def unload_model(self, to_cpu: bool) -> None:
        assert to_cpu
        self.on_gpu = False

    def transcribe(self, audio: Any, **options: Any) -> Any:
        assert self.on_gpu
        self.options = options
        words = [SimpleNamespace(word=" l", start=1.0, end=1.1), SimpleNamespace(word="'école", start=1.1, end=1.4)]
        common = {"start": 1.0, "end": 1.4, "avg_logprob": -0.2}
        return iter(
            [
                SimpleNamespace(text=" l'école", words=words, no_speech_prob=0.0, **common),
                SimpleNamespace(text=" Amara.org", words=None, no_speech_prob=0.0, **common),
            ]
        ), None


def test_transcribe_uses_the_configuration_and_filters() -> None:
    transcriber = WhisperTranscriber(CFG)
    model = transcriber._model = FakeModel()
    kept = transcriber.transcribe(np.zeros(16_000, dtype=np.float32))
    assert [(item.text, item.words) for item in kept] == [
        ("l'école", [Word("l", 1.0, 1.1), Word("'école", 1.1, 1.4, glued=True)])
    ]
    assert model.options["language"] == "fr"
    assert model.options["vad_filter"] is True
    assert model.options["word_timestamps"] is True
    assert model.options["condition_on_previous_text"] is False
    assert model.options["hotwords"] is None


def test_vocabulary_is_given_to_whisper() -> None:
    transcriber = WhisperTranscriber(SttCfg(vocabulary=["EIP", "claqué au sol"]))
    model = transcriber._model = FakeModel()
    transcriber.transcribe(np.zeros(16_000, dtype=np.float32))
    assert model.options["hotwords"] == "EIP, claqué au sol."


@pytest.mark.parametrize("handoff", [True, False])
def test_the_gpu_is_free_between_two_windows_when_models_take_turns(handoff: bool) -> None:
    transcriber = WhisperTranscriber(CFG, handoff=handoff)
    model = transcriber._model = FakeModel()
    for _ in range(2):
        transcriber.transcribe(np.zeros(16_000, dtype=np.float32))
        assert model.on_gpu is not handoff
