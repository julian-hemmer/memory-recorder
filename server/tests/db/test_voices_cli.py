from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from recorder.cli import main
from recorder.config import get_settings

from .factories import count_rows, make_device, make_recording, make_utterance, make_voice, make_window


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
