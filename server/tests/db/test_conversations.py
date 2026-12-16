from __future__ import annotations

import logging
import threading
from datetime import datetime

import pytest
from sqlalchemy import Engine, delete, select, text
from sqlalchemy.orm import Session

from recorder.config import ConversationCfg
from recorder.db import create_session_factory
from recorder.db.models import Device, Event, Recording, Segment
from recorder.pipeline.conversations import ConversationStage

from .factories import at, count_rows, make_device, make_recording, make_utterance, make_window

CFG = ConversationCfg(gap_s=60, min_s=10, short_gap_s=120, max_s=600)


class Setup:
    """Utterances last 3 seconds (see make_utterance)."""

    def __init__(self, engine: Engine, session: Session) -> None:
        self.session = session
        self.stage = ConversationStage(create_session_factory(engine), CFG)
        self.recording = make_recording(session, make_device(session))
        self.next_seq = 0
        session.commit()

    def say(self, *starts: float) -> None:
        """One transcribed window."""
        window = make_window(self.session, self.recording, self.next_seq, status="done")
        self.next_seq += 18
        for start in starts:
            make_utterance(self.session, window, start=start)
        self.session.commit()

    def run(self) -> None:
        while self.stage.step():
            pass
        self.session.rollback()  # see what the stage committed
        self.session.expire_all()

    def segments(self) -> list[Segment]:
        return list(self.session.scalars(select(Segment).order_by(Segment.starts_at, Segment.id)))

    def conversations(self) -> list[tuple[datetime, datetime, list[datetime]]]:
        return [
            (item.starts_at, item.ends_at, sorted(utterance.starts_at for utterance in item.utterances))
            for item in self.segments()
        ]


@pytest.fixture
def setup(engine: Engine, session: Session) -> Setup:
    return Setup(engine, session)


def test_nothing_to_do(setup: Setup) -> None:
    setup.say()
    assert setup.stage.step() is False


def test_utterances_become_conversations(setup: Setup, caplog: pytest.LogCaptureFixture) -> None:
    setup.say(0, 10, 100)
    with caplog.at_level(logging.INFO):
        setup.run()
    assert setup.conversations() == [(at(0), at(13), [at(0), at(10)]), (at(100), at(103), [at(100)])]
    assert "3 utterances" in caplog.text
    assert "bonjour" not in caplog.text
    assert setup.stage.step() is False


def test_a_conversation_continues_in_the_next_window(setup: Setup) -> None:
    setup.say(0, 10)
    setup.run()
    before = setup.segments()[0].id
    setup.say(20, 30)
    setup.run()
    assert setup.conversations() == [(at(0), at(33), [at(0), at(10), at(20), at(30)])]
    assert setup.segments()[0].id == before  # links to the conversation keep working


def test_a_late_window_joins_the_conversations_around_it(setup: Setup) -> None:
    setup.say(0, 10)
    setup.say(100, 110)
    setup.run()
    first, second = setup.segments()
    setup.session.add_all(Event(segment_id=item.id, what="rendez-vous") for item in (first, second))
    setup.session.commit()
    setup.say(50)
    setup.run()
    assert setup.conversations() == [(at(0), at(113), [at(0), at(10), at(50), at(100), at(110)])]
    assert setup.segments()[0].id == first.id
    assert count_rows(setup.session, "events") == 1


def test_late_speech_before_a_conversation_extends_it(setup: Setup) -> None:
    setup.say(100, 110)
    setup.run()
    setup.say(80)
    setup.run()
    assert setup.conversations() == [(at(80), at(113), [at(80), at(100), at(110)])]


def test_only_a_conversation_that_changed_must_be_summarised_again(setup: Setup) -> None:
    setup.say(0, 10, 100, 110)
    setup.run()
    for item in setup.segments():
        item.summary, item.key_facts = "résumé", ["fait"]
    setup.session.commit()
    setup.say(120)
    setup.run()
    assert [(item.summary, item.key_facts) for item in setup.segments()] == [("résumé", ["fait"]), (None, [])]


def test_a_full_conversation_is_left_alone(setup: Setup) -> None:
    setup.say(*range(0, 600, 10))
    setup.run()
    setup.say(600, 610)
    setup.run()
    assert [(start, end) for start, end, _ in setup.conversations()] == [(at(0), at(593)), (at(600), at(613))]


def test_recordings_are_grouped_separately(setup: Setup) -> None:
    setup.say(0)
    other = Device(id="pin-ffffff")
    setup.session.add(other)
    setup.session.flush()
    setup.recording = make_recording(setup.session, other)
    setup.say(5)
    setup.run()
    assert [(start, end) for start, end, _ in setup.conversations()] == [(at(0), at(3)), (at(5), at(8))]


def test_speech_after_a_deleted_conversation_opens_a_new_one(setup: Setup) -> None:
    setup.say(0, 10)
    setup.run()
    setup.session.execute(delete(Segment))
    setup.session.commit()
    setup.say(20)
    setup.run()
    assert setup.conversations() == [(at(20), at(23), [at(20)])]


@pytest.mark.parametrize("deleted", [Segment, Recording])
def test_a_deletion_in_progress_wins(setup: Setup, deleted: type[Segment] | type[Recording]) -> None:
    setup.say(0, 10)
    setup.run()
    setup.say(20)
    setup.session.execute(delete(deleted))  # not committed yet: the stage must wait for it
    worker = threading.Thread(target=setup.stage.step)
    worker.start()
    worker.join(0.5)
    assert worker.is_alive()
    setup.session.commit()
    worker.join(10)
    assert not worker.is_alive()
    expected = [at(20)] if deleted is Segment else []
    assert [item.starts_at for item in setup.segments()] == expected


def test_looking_for_work_does_not_read_the_whole_history(setup: Setup) -> None:
    """The worker polls every 2 seconds."""
    setup.say(0)
    setup.run()
    setup.session.execute(
        text(
            "INSERT INTO utterances (window_id, segment_id, starts_at, ends_at, text) "
            "SELECT window_id, segment_id, starts_at, ends_at, text FROM utterances, generate_series(1, 5000)"
        )
    )
    setup.session.execute(text("ANALYZE utterances"))
    plan = "\n".join(
        setup.session.scalars(text("EXPLAIN SELECT id FROM utterances WHERE segment_id IS NULL ORDER BY id LIMIT 1"))
    )
    assert "ix_utterances_segment_id" in plan
