from __future__ import annotations

import io
import sys
from collections.abc import Iterator

import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from recorder import cli
from recorder.cli import main
from recorder.config import get_settings
from recorder.db.models import NameEvidence, Voice
from recorder.pipeline.diarization import Diarization, Speaker
from recorder.pipeline.stt import SAMPLE_RATE, Audio

from .factories import count_rows, make_device, make_recording, make_segment, make_utterance, make_voice, make_window


@pytest.fixture(autouse=True)
def configured(database_url: URL, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DATABASE_URL", database_url.render_as_string(hide_password=False))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_list_then_merge(session: Session, capsys: pytest.CaptureFixture[str]) -> None:
    window = make_window(session, make_recording(session, make_device(session)))
    marc, unknown = make_voice(session, "Marc"), make_voice(session)
    make_utterance(session, window, voice=unknown)
    session.commit()

    main(["voices", "list"])
    _, first, second = capsys.readouterr().out.splitlines()
    assert first.split() == [str(marc.id), "0", "0", "-", "Marc"]
    assert second.split() == [str(unknown.id), "1", "0", "2026-12-14", "09:00", "Unknown", f"#{unknown.id}"]

    main(["voices", "merge", str(marc.id), str(unknown.id)])
    assert "(Marc)" in capsys.readouterr().out
    assert count_rows(session, "voices") == 1


def test_an_error_is_one_line(session: Session) -> None:
    with pytest.raises(SystemExit, match=r"^recorder: there is no voice #1$"):
        main(["voices", "merge", "1", "2"])


def test_name(session: Session, capsys: pytest.CaptureFixture[str]) -> None:
    marc, other = make_voice(session, "Marc"), make_voice(session)
    session.commit()
    main(["voices", "name", str(other.id), "Marc"])
    out = capsys.readouterr().out
    assert f"voice #{other.id} is now Marc" in out
    assert f"recorder voices merge {other.id} {marc.id}" in out
    main(["voices", "name", str(other.id), "--remove"])
    assert f"is now Unknown #{other.id}" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["voices", "name", str(other.id)])


class OneVoice:
    model = "speaker"

    def __init__(self, *_: object) -> None:
        pass

    def diarize(self, audio: Audio) -> Diarization:
        return Diarization([], [Speaker(0, 25, [1.0, 0.0])])


def test_enroll_from_the_standard_input(
    session: Session, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[object] = []

    def read(source: object) -> Audio:
        given.append(source.read() if isinstance(source, io.BytesIO) else source)
        return np.zeros(60 * SAMPLE_RATE, dtype=np.float32)

    monkeypatch.setattr(cli, "read_clip", read)
    monkeypatch.setattr(cli, "PyannoteDiarizer", OneVoice)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"audio")))
    main(["voices", "enroll", "-"])
    assert given == [b"audio"]
    voice = session.scalars(select(Voice)).one()
    assert voice.is_owner
    assert f"your voice is #{voice.id}, learned from 50 s of speech" in capsys.readouterr().out


def test_list_shows_a_suggested_name(session: Session, capsys: pytest.CaptureFixture[str]) -> None:
    window = make_window(session, make_recording(session, make_device(session)))
    voice = make_voice(session)
    segment = make_segment(session, window.recording)
    for _ in range(3):
        line = make_utterance(session, window, segment, voice, "Salut Marc")
        session.add(
            NameEvidence(voice_id=voice.id, segment_id=segment.id, utterance_id=line.id, name="Marc", cue="addressed")
        )
    session.commit()
    main(["voices", "list"])
    assert capsys.readouterr().out.splitlines()[1].endswith(f"Unknown #{voice.id}  (heard called Marc 3 times)")
