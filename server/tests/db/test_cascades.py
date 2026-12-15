from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from recorder.db.models import (
    Device,
    Event,
    NameEvidence,
    Recording,
    Segment,
    TextEmbedding,
    Utterance,
    Voice,
    VoiceEmbedding,
    Window,
)

from .factories import (
    at,
    count_rows,
    make_device,
    make_recording,
    make_segment,
    make_utterance,
    make_voice,
    make_window,
    unit_vector,
)

TABLES = (
    "devices",
    "recordings",
    "windows",
    "segments",
    "utterances",
    "events",
    "text_embeddings",
    "voices",
    "voice_embeddings",
    "name_evidence",
)


@dataclass
class World:
    device: Device
    recording: Recording
    window: Window
    segment: Segment
    utterance: Utterance
    voice_id: int


def build_world(session: Session, device_id: str = "pin-a1b2c3", boot_id: str = "3f9a01c2") -> World:
    device = make_device(session, device_id)
    recording = make_recording(session, device, boot_id)
    window = make_window(session, recording)
    segment = make_segment(session, recording)
    voice = make_voice(session, "Marc")
    utterance = make_utterance(session, window, segment, voice, "salut Marc, on se voit demain")
    session.add_all(
        [
            Event(segment_id=segment.id, what="rendez-vous", when_text="demain", when_at=at(86_400)),
            TextEmbedding(segment_id=segment.id, model="bge-m3", embedding=unit_vector(1024, 1)),
            VoiceEmbedding(
                voice_id=voice.id, utterance_id=utterance.id, model="speaker", embedding=unit_vector(256, 1)
            ),
            NameEvidence(
                voice_id=voice.id, segment_id=segment.id, utterance_id=utterance.id, name="Marc", cue="addressed"
            ),
        ]
    )
    session.commit()
    return World(device, recording, window, segment, utterance, voice.id)


def counts(session: Session) -> dict[str, int]:
    session.expire_all()
    return {table: count_rows(session, table) for table in TABLES}


def delete(session: Session, table: str, row_id: int | str) -> None:
    session.execute(text(f"DELETE FROM {table} WHERE id = :id"), {"id": row_id})
    session.commit()


def test_world_fixture_populates_every_table(session: Session) -> None:
    build_world(session)
    assert all(value == 1 for value in counts(session).values())


def test_deleting_a_device_removes_its_recordings_and_everything_derived(session: Session) -> None:
    world = build_world(session)
    delete(session, "devices", world.device.id)
    remaining = counts(session)
    for table in ("devices", "recordings", "windows", "segments", "utterances", "events", "text_embeddings"):
        assert remaining[table] == 0, table
    assert remaining["name_evidence"] == 0


def test_deleting_a_device_keeps_voices_but_detaches_embeddings_from_utterances(session: Session) -> None:
    world = build_world(session)
    delete(session, "devices", world.device.id)
    remaining = counts(session)
    assert remaining["voices"] == 1
    assert remaining["voice_embeddings"] == 1
    assert session.execute(text("SELECT utterance_id FROM voice_embeddings")).scalar() is None


def test_deleting_a_recording_removes_windows_segments_and_utterances(session: Session) -> None:
    world = build_world(session)
    delete(session, "recordings", world.recording.id)
    remaining = counts(session)
    assert remaining["devices"] == 1
    for table in ("recordings", "windows", "segments", "utterances", "events", "text_embeddings", "name_evidence"):
        assert remaining[table] == 0, table


def test_deleting_a_voice_removes_embeddings_and_evidence_but_keeps_utterances(session: Session) -> None:
    world = build_world(session)
    delete(session, "voices", world.voice_id)
    remaining = counts(session)
    assert remaining["voices"] == 0
    assert remaining["voice_embeddings"] == 0
    assert remaining["name_evidence"] == 0
    assert remaining["utterances"] == 1
    assert session.execute(text("SELECT voice_id FROM utterances")).scalar() is None


def test_deleting_a_segment_removes_its_utterances_events_embeddings_and_evidence(session: Session) -> None:
    world = build_world(session)
    delete(session, "segments", world.segment.id)
    remaining = counts(session)
    for table in ("segments", "utterances", "events", "text_embeddings", "name_evidence"):
        assert remaining[table] == 0, table
    assert remaining["windows"] == 1
    assert remaining["voices"] == 1
    assert remaining["voice_embeddings"] == 1


def test_deleting_a_window_removes_its_utterances(session: Session) -> None:
    world = build_world(session)
    delete(session, "windows", world.window.id)
    remaining = counts(session)
    assert remaining["windows"] == 0
    assert remaining["utterances"] == 0
    assert remaining["segments"] == 1


def test_deleting_an_utterance_detaches_embeddings_and_evidence(session: Session) -> None:
    world = build_world(session)
    delete(session, "utterances", world.utterance.id)
    remaining = counts(session)
    assert remaining["voice_embeddings"] == 1
    assert remaining["name_evidence"] == 1
    assert session.execute(text("SELECT utterance_id FROM voice_embeddings")).scalar() is None
    assert session.execute(text("SELECT utterance_id FROM name_evidence")).scalar() is None


def test_deleting_a_time_range_of_segments_leaves_other_conversations_intact(session: Session) -> None:
    recording = make_recording(session, make_device(session))
    window = make_window(session, recording)
    voice = make_voice(session)
    kept = []
    for index, start in enumerate((0, 3_600, 7_200, 10_800)):
        segment = make_segment(session, recording, start, start + 600)
        make_utterance(session, window, segment, voice, f"conversation numéro {index}", start)
        session.add(Event(segment_id=segment.id, what=f"tâche {index}"))
        session.add(TextEmbedding(segment_id=segment.id, model="other", embedding=unit_vector(8, index)))
        kept.append(segment.id)
    session.commit()

    session.execute(
        text("DELETE FROM segments WHERE starts_at >= :start AND starts_at < :end"),
        {"start": at(3_600), "end": at(10_800)},
    )
    session.commit()

    survivors = session.execute(text("SELECT id FROM segments ORDER BY starts_at")).scalars().all()
    assert survivors == [kept[0], kept[3]]
    for table in ("utterances", "events", "text_embeddings"):
        assert count_rows(session, table) == 2, table
    assert count_rows(session, "windows") == 1
    assert count_rows(session, "voices") == 1


def test_orm_delete_of_a_device_relies_on_the_database_cascade(session: Session) -> None:
    world = build_world(session)
    session.delete(world.device)
    session.commit()
    remaining = counts(session)
    for table in ("devices", "recordings", "windows", "segments", "utterances", "events", "text_embeddings"):
        assert remaining[table] == 0, table


def test_orm_delete_of_a_voice_cascades_to_embeddings(session: Session) -> None:
    world = build_world(session)
    voice = session.get(Voice, world.voice_id)
    assert voice is not None
    session.delete(voice)
    session.commit()
    assert counts(session)["voice_embeddings"] == 0


def test_two_devices_do_not_share_cascades(session: Session) -> None:
    first = build_world(session, "pin-000001", "aaaaaaa1")
    build_world(session, "pin-000002", "bbbbbbb2")
    delete(session, "devices", first.device.id)
    remaining = counts(session)
    for table in ("devices", "recordings", "windows", "segments", "utterances", "events", "text_embeddings"):
        assert remaining[table] == 1, table
