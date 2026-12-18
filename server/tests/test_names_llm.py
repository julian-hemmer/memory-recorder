"""The real language model on the synthetic dialogues. Needs Ollama, so it only runs when asked:

    RECORDER_TEST_OLLAMA=http://localhost:11434 uv run pytest tests/test_names_llm.py

(`RECORDER_TEST_LLM_MODEL` to try another model than the configured one.)
"""

from __future__ import annotations

import os

import pytest

from recorder.config import LlmCfg
from recorder.pipeline.llm import OllamaClient
from recorder.pipeline.names import find_names

from .name_dialogues import DIALOGUES, VOICE_IDS, Dialogue

URL = os.environ.get("RECORDER_TEST_OLLAMA", "")
pytestmark = pytest.mark.skipif(not URL, reason="RECORDER_TEST_OLLAMA is not set")
BY_VOICE = {voice_id: letter for letter, voice_id in VOICE_IDS.items()}


@pytest.fixture(scope="module")
def llm() -> OllamaClient:
    model = os.environ.get("RECORDER_TEST_LLM_MODEL") or LlmCfg().model
    return OllamaClient(LlmCfg(base_url=URL, model=model))


@pytest.mark.parametrize("dialogue", DIALOGUES, ids=lambda dialogue: dialogue.title)
def test_the_model_finds_who_is_who(llm: OllamaClient, dialogue: Dialogue) -> None:
    found = find_names(dialogue.as_lines(), llm)
    assert {BY_VOICE[item.voice_id]: item.name for item in found} == dialogue.expected
