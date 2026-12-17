from __future__ import annotations

import os
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import Engine, delete, func, select, update
from sqlalchemy.orm import Session

from recorder.audio.codecs import encode_ima_adpcm
from recorder.audio.spool import Spool
from recorder.config import WindowCfg
from recorder.db import create_session_factory
from recorder.db.models import Chunk, Device, Recording, Utterance, Voice, VoiceEmbedding, Window
from recorder.pipeline.diarization import Diarization, Speaker, Turn
from recorder.pipeline.stt import Audio, Sentence, Word
from recorder.pipeline.transcription import TranscriptionStage

from .factories import at, count_rows, make_device, make_recording, unit_vector

RATE = 16_000
CFG = WindowCfg(length_s=3, max_gap_s=30, idle_flush_s=120, max_attempts=2, retry_delay_s=60, lease_s=600)


class FakeStt:
    def __init__(self) -> None:
        self.sentences = [Sentence("bonjour", 0.25, 0.75, words=[Word("bonjour", 0.25, 0.75)])]
        self.heard: list[Audio] = []
        self.error: Exception | None = None
        self.meanwhile: Callable[[], None] = lambda: None

    def load(self) -> None:
        pass

    def transcribe(self, audio: Audio) -> list[Sentence]:
        self.heard.append(audio)
        self.meanwhile()
        if self.error:
            raise self.error
        return self.sentences


class FakeDiarizer:
    model = "fake"

    def __init__(self) -> None:
        self.heard: list[Audio] = []
        self.turns = [Turn(0, 3, slot=0)]
        self.speakers: list[Speaker] = []
        self.error: Exception | None = None

    def diarize(self, audio: Audio) -> Diarization:
        self.heard.append(audio)
        if self.error:
            raise self.error
        return Diarization(self.turns, self.speakers)


class Setup:
    """One recording whose chunks last one second."""

    def __init__(self, engine: Engine, session: Session, root: Path) -> None:
        self.session = session
        self.spool = Spool(root)
        self.stt = FakeStt()
        self.diarizer = FakeDiarizer()
        self.stage = TranscriptionStage(create_session_factory(engine), self.spool, self.stt, CFG, self.diarizer)
        self.recording = make_recording(session, make_device(session))
        session.commit()

    def path(self, seq: int) -> Path:
        return self.spool.path(self.recording.device_id, self.recording.boot_id, seq)

    def add(self, *seqs: int, start: float | None = None, age_s: float = 0, body: bytes | None = None) -> None:
        for seq in seqs:
            self.session.add(
                Chunk(
                    recording_id=self.recording.id,
                    seq=seq,
                    starts_at=at(seq if start is None else start),
                    codec="pcm_s16le",
                    sample_rate=RATE,
                    n_samples=RATE,
                    created_at=func.now() - timedelta(seconds=age_s),
                )
            )
            self.spool.write(self.path(seq), np.full(RATE, seq, "<i2").tobytes() if body is None else body)
        self.session.commit()

    def window(self) -> Window:
        self.session.expire_all()
        return self.session.scalars(select(Window)).one()

    def spooled(self) -> list[int]:
        return sorted(int(path.stem) for path in self.spool.root.rglob("*.chunk"))

    def expire_lease(self) -> None:
        self.session.execute(update(Window).values(locked_until=func.now() - timedelta(seconds=1)))
        self.session.commit()


@pytest.fixture
def setup(engine: Engine, session: Session, tmp_path: Path) -> Setup:
    return Setup(engine, session, tmp_path / "spool")


def test_a_window_becomes_utterances_and_its_audio_is_deleted(setup: Setup) -> None:
    setup.add(0, 1, 2, 3)
    assert setup.stage.step() is True
    window = setup.window()
    assert (window.status, window.first_seq, window.last_seq, window.attempts) == ("done", 0, 2, 1)
    assert (window.starts_at, window.ends_at) == (at(0), at(3))
    assert window.processed_at is not None
    assert window.locked_until is None
    assert len(window.offset_map) == 3
    utterance = setup.session.scalars(select(Utterance)).one()
    assert (utterance.text, utterance.starts_at, utterance.ends_at) == ("bonjour", at(0.25), at(0.75))
    assert utterance.words == [{"word": "bonjour", "start": 0.0, "end": 0.5}]
    assert [round(float(value) * 32768) for value in setup.stt.heard[0][:: RATE // 2]] == [0, 0, 1, 1, 2, 2]

    assert setup.spooled() == [3]  # still waiting for a full window
    assert setup.stage.step() is False


def test_an_incomplete_window_is_flushed_when_nothing_arrives(setup: Setup) -> None:
    setup.add(0, age_s=130)
    assert setup.stage.step() is True
    assert setup.spooled() == []


def test_times_are_right_after_a_gap(setup: Setup) -> None:
    setup.add(0)
    setup.add(1, start=21)
    setup.add(2, start=22)
    setup.stt.sentences = [
        Sentence("avant", 0.5, 1.0),
        Sentence("autour", 0.5, 1.5, words=[Word("au", 0.5, 1.0), Word("tour", 1.0, 1.5)]),
        Sentence("après", 1.0, 2.5),
    ]
    setup.stage.step()
    utterances = setup.session.scalars(select(Utterance).order_by(Utterance.id)).all()
    assert [(item.starts_at, item.ends_at) for item in utterances] == [
        (at(0.5), at(1)),
        (at(0.5), at(21.5)),
        (at(21), at(22.5)),
    ]
    assert utterances[1].words[1] == {"word": "tour", "start": 20.5, "end": 21.0}


def test_a_clock_that_steps_back_does_not_lose_the_window(setup: Setup) -> None:
    setup.add(0, start=10)
    setup.add(1, start=5)
    setup.add(2, start=6)
    setup.stt.sentences = [Sentence("bonjour", 0.5, 1.5)]
    setup.stage.step()
    assert setup.window().status == "done"
    utterance = setup.session.scalars(select(Utterance)).one()
    assert utterance.starts_at == utterance.ends_at == at(10.5)


def test_adpcm_padding_is_not_transcribed(setup: Setup) -> None:
    setup.add(0, age_s=130, body=encode_ima_adpcm(np.zeros(RATE, np.int16)))
    setup.session.execute(update(Chunk).values(codec="ima_adpcm_256"))
    setup.session.commit()
    setup.stage.step()
    assert [len(audio) for audio in setup.stt.heard] == [RATE]


def test_a_late_chunk_gets_its_own_window(setup: Setup) -> None:
    setup.add(0, 2, age_s=130)
    while setup.stage.step():
        pass
    setup.add(1, age_s=130)
    assert setup.stage.step() is True
    assert setup.spooled() == []
    ranges = setup.session.execute(select(Window.first_seq, Window.last_seq).order_by(Window.id)).all()
    assert [tuple(row) for row in ranges] == [(0, 0), (2, 2), (1, 1)]


def test_a_failed_window_is_retried_later_then_given_up(setup: Setup) -> None:
    setup.add(0, 1, 2)
    setup.stt.error = RuntimeError("out of memory")
    assert setup.stage.step() is True
    window = setup.window()
    assert (window.status, window.attempts, window.last_error) == ("processing", 1, "RuntimeError: out of memory")
    assert setup.spooled() == [0, 1, 2]
    assert setup.stage.step() is False  # not before retry_delay_s
    soon, later = (func.now() + timedelta(seconds=seconds) for seconds in (30, 60))
    assert setup.session.execute(select(Window.locked_until.between(soon, later))).scalar_one()

    setup.expire_lease()
    assert setup.stage.step() is True
    window = setup.window()
    assert (window.status, window.attempts, window.locked_until) == ("failed", 2, None)
    assert setup.spooled() == []
    assert setup.stage.step() is False


def test_a_retry_can_succeed(setup: Setup) -> None:
    setup.add(0, 1, 2)
    setup.stt.error = RuntimeError("out of memory")
    setup.stage.step()
    setup.stt.error = None
    setup.expire_lease()
    setup.stage.step()
    assert (setup.window().status, setup.window().last_error) == ("done", None)
    assert count_rows(setup.session, "utterances") == 1


def test_a_window_that_kills_the_worker_is_given_up(setup: Setup) -> None:
    setup.add(0, 1, 2)
    setup.stage.plan()
    for _ in range(CFG.max_attempts):
        assert setup.stage.claim() is not None  # and the worker dies
        setup.expire_lease()
    assert setup.stage.step() is True
    assert setup.stt.heard == []
    assert setup.window().status == "failed"
    assert setup.spooled() == []


def test_a_refused_row_does_not_leak_the_transcript(setup: Setup, caplog: pytest.LogCaptureFixture) -> None:
    setup.add(0, 1, 2)
    setup.stt.sentences = [Sentence("un secret\x00", 0, 1)]
    setup.stage.step()
    assert count_rows(setup.session, "utterances") == 0
    assert setup.window().last_error
    assert "secret" not in caplog.text + (setup.window().last_error or "")


def test_unreadable_chunks_are_skipped(setup: Setup) -> None:
    setup.add(0)
    setup.add(1, body=b"odd")
    setup.add(2)
    setup.stage.plan()
    setup.path(0).unlink()
    setup.stt.sentences = [Sentence("bonjour", 0, 1)]
    setup.stage.step()
    assert setup.window().status == "done"
    assert setup.session.scalars(select(Utterance.starts_at)).one() == at(2)


def test_audio_lost_in_a_restart_fails_at_once(setup: Setup) -> None:
    setup.add(0, 1, 2)
    setup.stage.plan()
    for seq in range(3):
        setup.path(seq).unlink()
    setup.stage.step()
    assert (setup.window().status, setup.window().last_error) == ("failed", "no audio left in the spool")


def test_chunks_without_audio_are_never_planned(setup: Setup) -> None:
    setup.add(0, 1, 2)
    for seq in range(3):
        setup.path(seq).unlink()
    assert setup.stage.step() is False
    assert count_rows(setup.session, "windows") == 0


def test_a_result_is_ignored_once_another_worker_took_the_window(setup: Setup) -> None:
    setup.add(0, 1, 2)

    def taken_over() -> None:
        setup.expire_lease()
        assert setup.stage.claim() is not None

    setup.stt.meanwhile = taken_over
    setup.stage.step()
    assert (setup.window().status, setup.window().attempts) == ("processing", 2)
    assert count_rows(setup.session, "utterances") == 0
    assert setup.spooled() == [0, 1, 2]


def test_a_recording_deleted_during_transcription(setup: Setup) -> None:
    setup.add(0, 1, 2)

    def deleted() -> None:
        setup.session.execute(delete(Recording))
        setup.session.commit()

    setup.stt.meanwhile = deleted
    setup.stage.step()
    assert count_rows(setup.session, "utterances") == 0
    assert setup.spooled() == [0, 1, 2]  # could be a chunk that /ingest is about to commit
    long_ago = time.time() - 3600
    for path in setup.spool.root.rglob("*.chunk"):
        os.utime(path, (long_ago, long_ago))
    setup.stage.step()
    assert setup.spooled() == []


def test_audio_left_by_a_crash_after_the_commit_is_deleted(setup: Setup) -> None:
    setup.add(0, 1, 2)
    setup.stage.step()
    setup.spool.write(setup.path(1), b"left over")
    setup.stage.step()
    assert setup.spooled() == []
    assert count_rows(setup.session, "windows") == 1


def test_devices_are_planned_separately(setup: Setup) -> None:
    setup.add(0, 1)
    other = Device(id="pin-ffffff")
    setup.session.add(other)
    setup.session.flush()
    setup.recording = make_recording(setup.session, other)
    setup.add(2)
    assert setup.stage.step() is False


DIALOGUE = Sentence("Ça va ? Oui.", 0.5, 2, words=[Word("Ça", 0.5, 0.7), Word("va ?", 0.7, 0.9), Word("Oui.", 1.5, 2)])


def test_an_utterance_has_one_speaker(setup: Setup) -> None:
    setup.add(0, 1, 2)
    setup.stt.sentences = [DIALOGUE]
    setup.diarizer.turns = [Turn(0, 1, slot=0), Turn(1, 3, slot=1)]
    setup.stage.step()
    question, answer = setup.session.scalars(select(Utterance).order_by(Utterance.starts_at))
    assert (question.text, question.speaker_slot, question.ends_at) == ("Ça va ?", 0, at(0.9))
    assert (answer.text, answer.speaker_slot, answer.starts_at, answer.ends_at) == ("Oui.", 1, at(1.5), at(2))
    assert answer.words == [{"word": "Oui.", "start": 0.0, "end": 0.5}]


def test_the_transcript_is_kept_when_the_speakers_cannot_be_found(
    setup: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    setup.add(0, 1, 2)
    setup.stt.sentences = [DIALOGUE]
    setup.diarizer.error = OSError("gated model")
    setup.stage.step()
    assert setup.window().status == "done"
    utterance = setup.session.scalars(select(Utterance)).one()
    assert (utterance.text, utterance.speaker_slot) == ("Ça va ? Oui.", None)
    assert "gated model" in caplog.text


def test_speakers_are_not_looked_for_when_nothing_was_said(setup: Setup) -> None:
    setup.add(0, 1, 2)
    setup.stt.sentences = []
    setup.stage.step()
    assert setup.diarizer.heard == []
    assert setup.window().status == "done"


def test_a_speaker_is_recognised_in_the_next_window(setup: Setup) -> None:
    setup.stt.sentences = [DIALOGUE]
    setup.diarizer.turns = [Turn(0, 1, slot=0), Turn(1, 3, slot=1)]
    anna, bob = unit_vector(4, 0), unit_vector(4, 1)
    setup.diarizer.speakers = [Speaker(0, 60, anna), Speaker(1, 50, bob)]
    setup.add(0, 1, 2)
    setup.stage.step()
    setup.diarizer.speakers = [Speaker(0, 60, bob), Speaker(1, 50, anna)]
    setup.add(3, 4, 5)
    setup.stage.step()
    voices = setup.session.scalars(select(Utterance.voice_id).order_by(Utterance.starts_at)).all()
    assert voices[0] is not None
    assert voices == [voices[0], voices[1], voices[1], voices[0]]
    assert voices[0] != voices[1]
    assert set(setup.session.scalars(select(VoiceEmbedding.model))) == {"fake"}


def test_no_voice_is_learned_from_a_window_taken_over(setup: Setup) -> None:
    setup.add(0, 1, 2)
    setup.diarizer.speakers = [Speaker(0, 60, unit_vector(4, 0))]

    def taken_over() -> None:
        setup.expire_lease()
        assert setup.stage.claim() is not None

    setup.stt.meanwhile = taken_over
    setup.stage.step()
    assert setup.session.scalars(select(Voice)).all() == []
