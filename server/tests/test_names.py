from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, ClassVar

import pytest

from recorder.config import LlmCfg
from recorder.db.models import NameCue
from recorder.pipeline.llm import LlmAnswerError, LlmError, OllamaClient
from recorder.pipeline.names import (
    SCHEMA,
    Cue,
    Found,
    Line,
    attribute,
    clean_name,
    find_names,
    fold,
    parse,
    parts,
    says,
    transcript,
)

from .name_dialogues import DIALOGUES, INTRODUCED, VOICE_IDS, Dialogue

BY_VOICE = {voice_id: letter for letter, voice_id in VOICE_IDS.items()}


class PerfectLlm:
    """Answers what the dialogue says a good model would, for the lines it is shown."""

    def __init__(self, dialogue: Dialogue) -> None:
        self.dialogue = dialogue
        self.prompts: list[str] = []

    def chat_json(self, system: str, user: str, schema: dict[str, Any]) -> Any:
        assert schema is SCHEMA
        self.prompts.append(user)
        shown = [int(line.split(" ", 1)[0]) for line in user.splitlines()]
        cues = [
            {"line": number, "name": cue[0], "cue": cue[1].value}
            for number in shown
            if (cue := self.dialogue.lines[number - 1][2]) is not None
        ]
        return {"cues": cues}


def named(found: list[Found]) -> dict[str, str]:
    return {BY_VOICE[item.voice_id]: item.name for item in found}


@pytest.mark.parametrize("dialogue", DIALOGUES, ids=lambda dialogue: dialogue.title)
def test_a_perfect_model_gives_each_name_to_the_right_voice(dialogue: Dialogue) -> None:
    assert named(find_names(dialogue.as_lines(), PerfectLlm(dialogue))) == dialogue.expected


def test_the_transcript_shows_letters_not_names() -> None:
    llm = PerfectLlm(DIALOGUES[1])
    find_names(DIALOGUES[1].as_lines(), llm)
    assert llm.prompts == [
        "1 [A] Je te présente Julie, elle bosse avec moi.\n"
        "2 [B] Enchantée !\n"
        "3 [C] Enchanté, moi c'est Karim.\n"
        "4 [B] Tu fais quoi dans la vie, Karim ?\n"
        "5 [C] Je suis à l'EIP avec lui."
    ]
    lines = DIALOGUES[4].as_lines()
    assert transcript(lines, range(1)) == "1 [?] Hé Paul, tu peux venir ?"
    assert transcript(lines, range(1, 3)) == "2 [A] J'arrive !\n3 [B] Il est toujours en retard lui."


def test_names() -> None:
    assert fold(" Élodie  Marie ") == "elodie marie"
    assert clean_name("marc") == "Marc"
    assert clean_name(" Jean-Pierre. ") == "Jean-Pierre"
    assert clean_name("McFly") == "McFly"
    assert clean_name("Monsieur") is None
    assert clean_name("les gars") is None
    assert clean_name("R2D2") is None
    assert clean_name("un deux trois quatre") is None
    assert clean_name("") is None
    assert says("Salut marc, ça va ?", "Marc")
    assert says("Bravo Élodie !", "elodie")
    assert not says("Marcel est là", "Marc")
    assert not says("Bonjour", "Julie")


def test_the_answer_is_checked() -> None:
    lines = DIALOGUES[0].as_lines()
    answer = {
        "cues": [
            {"line": 1, "name": "Marc", "cue": "addressed"},
            {"line": 2, "name": "Marc", "cue": "addressed"},  # not in that line
            {"line": 9, "name": "Marc", "cue": "addressed"},  # no such line
            {"line": 1, "name": "Marc", "cue": "shouted"},
            {"line": "1", "name": "Marc", "cue": "addressed"},
            {"line": 1, "name": 3, "cue": "addressed"},
            "Marc",
        ]
    }
    assert parse(answer, lines, range(len(lines))) == [Cue(0, "Marc", NameCue.ADDRESSED)]
    assert parse(answer, lines, range(1, 4)) == []  # line 1 is not in that part
    wrong_answers: list[Any] = [{"names": []}, [], "none", None]
    for wrong in wrong_answers:
        with pytest.raises(LlmAnswerError):
            parse(wrong, lines, range(len(lines)))


def test_the_one_who_answers() -> None:
    lines = DIALOGUES[0].as_lines()
    assert attribute(lines, Cue(0, "Marc", NameCue.ADDRESSED)) == Found(102, 1, "Marc", NameCue.ADDRESSED)
    assert attribute(lines, Cue(3, "Marc", NameCue.ADDRESSED)) is None  # nobody answers the last line
    assert attribute(lines, Cue(1, "Karim", NameCue.SELF_INTRODUCED)) == Found(102, 2, "Karim", NameCue.SELF_INTRODUCED)
    late = DIALOGUES[0].as_lines(gap_s=30)
    assert attribute(late, Cue(0, "Marc", NameCue.ADDRESSED)) is None  # half a minute later is not an answer


def test_the_one_who_answers_skips_the_speaker_and_stops_at_someone_unknown() -> None:
    base = DIALOGUES[0].as_lines()
    keep_talking = [base[0], Line(2, 101, base[1].starts_at, base[1].ends_at, "Tu viens ?"), *base[2:]]
    assert attribute(keep_talking, Cue(0, "Marc", NameCue.ADDRESSED)) == Found(102, 1, "Marc", NameCue.ADDRESSED)
    assert attribute(keep_talking[:2] + keep_talking[2:2], Cue(0, "Marc", NameCue.ADDRESSED)) is None
    unknown = [base[0], Line(2, None, base[1].starts_at, base[1].ends_at, "Ouais"), *base[2:]]
    assert attribute(unknown, Cue(0, "Marc", NameCue.ADDRESSED)) is None


def test_who_says_a_name_to_someone_else_is_not_called_that() -> None:
    dialogue = DIALOGUES[7]  # "Julie, tu me passes le sel ?" … "Elle cuisine trop bien, Julie."
    wrong = Dialogue(
        dialogue.title,
        [*dialogue.lines[:2], ("B", "Elle cuisine trop bien, Julie.", ("Julie", INTRODUCED)), *dialogue.lines[3:]],
        {},
    )
    assert named(find_names(wrong.as_lines(), PerfectLlm(wrong))) == {"C": "Julie"}  # not A, who answered B
    introduction = DIALOGUES[1]  # B says "moi c'est Karim", then is called Karim: both count
    found = find_names(introduction.as_lines(), PerfectLlm(introduction))
    assert sorted((BY_VOICE[item.voice_id], item.cue.value) for item in found if item.name == "Karim") == [
        ("B", "addressed"),
        ("B", "self_introduced"),
    ]


def test_long_conversations_are_read_in_parts() -> None:
    assert parts(10) == [range(10)]
    assert parts(150) == [range(150)]
    assert parts(300) == [range(0, 150), range(140, 290), range(280, 300)]
    assert parts(151) == [range(0, 150), range(140, 151)]
    dialogue = Dialogue("long", [("A", "Oui.", None)] * 145 + list(DIALOGUES[0].lines) + [("A", "Bon.", None)] * 5, {})
    llm = PerfectLlm(dialogue)
    found = find_names(dialogue.as_lines(gap_s=1), llm)
    assert len(llm.prompts) == 2
    assert [(item.utterance_id, item.name) for item in found] == [(146, "Marc")]  # read twice, kept once


# -- Ollama, against a fake server ----------------------------------------------------------------------------------


class FakeOllama(BaseHTTPRequestHandler):
    models: ClassVar[set[str]] = set()
    calls: ClassVar[list[tuple[str, dict[str, Any]]]] = []
    answer: ClassVar[str] = '{"cues": []}'

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append((self.path, body))
        if self.path == "/api/show" and body["model"] not in self.models:
            self.send_error(404, "model not found")
            return
        if self.path == "/api/pull":
            self.models.add(body["model"])
        reply = {"message": {"content": self.answer}} if self.path == "/api/chat" else {"status": "success"}
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def ollama() -> Iterator[str]:
    FakeOllama.models, FakeOllama.calls, FakeOllama.answer = set(), [], '{"cues": []}'
    server = HTTPServer(("127.0.0.1", 0), FakeOllama)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_ollama_pulls_the_model_once_then_answers(ollama: str) -> None:
    client = OllamaClient(LlmCfg(base_url=ollama + "/", model="qwen3.5:9b", keep_alive="30m"))
    assert client.chat_json("system", "user", SCHEMA) == {"cues": []}
    assert client.chat_json("system", "again", SCHEMA) == {"cues": []}
    assert [path for path, _ in FakeOllama.calls] == ["/api/show", "/api/pull", "/api/chat", "/api/chat"]
    chat = FakeOllama.calls[2][1]
    assert chat["format"] == SCHEMA
    assert chat["think"] is False
    assert chat["keep_alive"] == "30m"
    assert chat["options"] == {"temperature": 0, "num_ctx": 8192, "num_predict": 1024}
    assert chat["messages"][1] == {"role": "user", "content": "user"}


def test_ollama_with_handoff_leaves_the_gpu(ollama: str) -> None:
    FakeOllama.models.add("qwen3.5:9b")
    OllamaClient(LlmCfg(base_url=ollama), handoff=True).chat_json("s", "u", SCHEMA)
    assert [path for path, _ in FakeOllama.calls] == ["/api/show", "/api/chat"]
    assert FakeOllama.calls[1][1]["keep_alive"] == "0"


def test_ollama_errors(ollama: str) -> None:
    FakeOllama.models.add("qwen3.5:9b")
    FakeOllama.answer = "not json"
    with pytest.raises(LlmAnswerError, match="did not answer in JSON"):
        OllamaClient(LlmCfg(base_url=ollama)).chat_json("s", "u", SCHEMA)
    with pytest.raises(LlmError, match=r"Ollama at http://127\.0\.0\.1:9 "):
        OllamaClient(LlmCfg(base_url="http://127.0.0.1:9", timeout_s=2)).chat_json("s", "u", SCHEMA)
