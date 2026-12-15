from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from recorder.db.models import (
    Base,
    Device,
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
    T0,
    at,
    make_device,
    make_recording,
    make_segment,
    make_utterance,
    make_voice,
    make_window,
    unit_vector,
)


def expect_violation(session: Session, instance: Base, constraint: str) -> None:
    session.add(instance)
    with pytest.raises(IntegrityError, match=constraint):
        session.flush()
    session.rollback()


@pytest.mark.parametrize("device_id", ["pin-a1b2c3", "relay_01", "A-b_9", "x" * 64])
def test_valid_device_ids_are_accepted(session: Session, device_id: str) -> None:
    make_device(session, device_id)
    session.commit()


@pytest.mark.parametrize("device_id", ["", "pin a1", "pin;drop", "pin-é", "x" * 65, "pin-a1\n"])
def test_invalid_device_ids_are_rejected(session: Session, device_id: str) -> None:
    expect_violation(session, Device(id=device_id), "ck_devices_id_format")


@pytest.mark.parametrize(
    ("column", "constraint"),
    [
        ("battery_mv", "ck_devices_battery_mv_non_negative"),
        ("dropped_chunks", "ck_devices_dropped_chunks_non_negative"),
        ("buffer_ready", "ck_devices_buffer_ready_non_negative"),
    ],
)
def test_negative_telemetry_is_rejected(session: Session, column: str, constraint: str) -> None:
    expect_violation(session, Device(id="pin-a1b2c3", **{column: -1}), constraint)


def test_device_defaults(session: Session) -> None:
    device = make_device(session)
    session.commit()
    session.refresh(device)
    assert device.muted is False
    assert device.sleep_until is None
    assert device.created_at is not None


@pytest.mark.parametrize("boot_id", ["3F9A01C2", "3f9a01c", "3f9a01c22", "zzzzzzzz", ""])
def test_invalid_boot_ids_are_rejected(session: Session, boot_id: str) -> None:
    device = make_device(session)
    expect_violation(
        session,
        Recording(device_id=device.id, boot_id=boot_id, started_at=T0, timezone="Europe/Paris"),
        "ck_recordings_boot_id_format",
    )


def test_one_recording_per_device_boot(session: Session) -> None:
    device = make_device(session)
    make_recording(session, device)
    expect_violation(
        session,
        Recording(device_id=device.id, boot_id="3f9a01c2", started_at=T0, timezone="Europe/Paris"),
        "uq_recordings_device_id_boot_id",
    )


def test_same_boot_id_is_allowed_on_another_device(session: Session) -> None:
    make_recording(session, make_device(session, "pin-000001"))
    make_recording(session, make_device(session, "pin-000002"))
    session.commit()


def test_recording_requires_an_existing_device(session: Session) -> None:
    expect_violation(
        session,
        Recording(device_id="pin-ffffff", boot_id="3f9a01c2", started_at=T0, timezone="Europe/Paris"),
        "fk_recordings_device_id_devices",
    )


def test_window_rejects_unknown_status(session: Session) -> None:
    recording = make_recording(session, make_device(session))
    window = Window(recording_id=recording.id, first_seq=0, last_seq=1, starts_at=at(0), ends_at=at(10), status="weird")
    expect_violation(session, window, "ck_windows_status_known")


def test_window_rejects_inverted_sequence_range(session: Session) -> None:
    recording = make_recording(session, make_device(session))
    window = Window(recording_id=recording.id, first_seq=5, last_seq=2, starts_at=at(0), ends_at=at(10))
    expect_violation(session, window, "ck_windows_seq_order")


def test_window_rejects_inverted_time_range(session: Session) -> None:
    recording = make_recording(session, make_device(session))
    window = Window(recording_id=recording.id, first_seq=0, last_seq=1, starts_at=at(10), ends_at=at(0))
    expect_violation(session, window, "ck_windows_time_order")


def test_window_rejects_negative_attempts(session: Session) -> None:
    recording = make_recording(session, make_device(session))
    window = Window(recording_id=recording.id, first_seq=0, last_seq=1, starts_at=at(0), ends_at=at(10), attempts=-1)
    expect_violation(session, window, "ck_windows_attempts_non_negative")


def test_window_first_sequence_is_unique_per_recording(session: Session) -> None:
    recording = make_recording(session, make_device(session))
    make_window(session, recording, first_seq=0)
    window = Window(recording_id=recording.id, first_seq=0, last_seq=3, starts_at=at(0), ends_at=at(10))
    expect_violation(session, window, "uq_windows_recording_id_first_seq")


def test_window_defaults(session: Session) -> None:
    window = make_window(session, make_recording(session, make_device(session)))
    session.commit()
    session.refresh(window)
    assert window.status == "pending"
    assert window.attempts == 0
    assert window.offset_map == []
    assert window.locked_until is None


def test_segment_rejects_inverted_time_range(session: Session) -> None:
    recording = make_recording(session, make_device(session))
    expect_violation(
        session, Segment(recording_id=recording.id, starts_at=at(60), ends_at=at(0)), "ck_segments_time_order"
    )


def test_utterance_rejects_negative_speaker_slot(session: Session) -> None:
    window = make_window(session, make_recording(session, make_device(session)))
    utterance = Utterance(window_id=window.id, starts_at=at(0), ends_at=at(1), text="bonjour", speaker_slot=-1)
    expect_violation(session, utterance, "ck_utterances_speaker_slot_non_negative")


def test_utterance_rejects_inverted_time_range(session: Session) -> None:
    window = make_window(session, make_recording(session, make_device(session)))
    utterance = Utterance(window_id=window.id, starts_at=at(5), ends_at=at(1), text="bonjour")
    expect_violation(session, utterance, "ck_utterances_time_order")


def test_utterance_stores_word_timestamps(session: Session) -> None:
    window = make_window(session, make_recording(session, make_device(session)))
    words = [{"word": "bonjour", "start": 0.0, "end": 0.4}, {"word": "tout", "start": 0.5, "end": 0.7}]
    utterance = Utterance(window_id=window.id, starts_at=at(0), ends_at=at(1), text="bonjour tout", words=words)
    session.add(utterance)
    session.commit()
    session.refresh(utterance)
    assert utterance.words == words


@pytest.mark.parametrize("name", ["", "   ", "\t\n"])
def test_voice_rejects_blank_names(session: Session, name: str) -> None:
    expect_violation(session, Voice(name=name), "ck_voices_name_not_blank")


def test_voice_may_be_unnamed(session: Session) -> None:
    voice = make_voice(session)
    session.commit()
    assert voice.name is None


def test_only_one_owner_voice_exists(session: Session) -> None:
    make_voice(session, "Me", is_owner=True)
    expect_violation(session, Voice(name="Someone", is_owner=True), "uq_voices_single_owner")


def test_many_non_owner_voices_are_allowed(session: Session) -> None:
    for name in ("Marc", "Julie", None, None):
        make_voice(session, name)
    session.commit()


def test_owner_can_be_replaced_after_deletion(session: Session) -> None:
    owner = make_voice(session, "Me", is_owner=True)
    session.delete(owner)
    session.flush()
    make_voice(session, "New me", is_owner=True)
    session.commit()


def test_name_evidence_rejects_unknown_cue(session: Session) -> None:
    recording = make_recording(session, make_device(session))
    voice = make_voice(session)
    segment = make_segment(session, recording)
    evidence = NameEvidence(voice_id=voice.id, segment_id=segment.id, name="Marc", cue="gossip")
    expect_violation(session, evidence, "ck_name_evidence_cue_known")


@pytest.mark.parametrize("confidence", [-0.1, 1.5])
def test_name_evidence_rejects_out_of_range_confidence(session: Session, confidence: float) -> None:
    recording = make_recording(session, make_device(session))
    voice = make_voice(session)
    segment = make_segment(session, recording)
    evidence = NameEvidence(
        voice_id=voice.id, segment_id=segment.id, name="Marc", cue="addressed", confidence=confidence
    )
    expect_violation(session, evidence, "ck_name_evidence_confidence_range")


def test_name_evidence_rejects_blank_name(session: Session) -> None:
    recording = make_recording(session, make_device(session))
    voice = make_voice(session)
    segment = make_segment(session, recording)
    evidence = NameEvidence(voice_id=voice.id, segment_id=segment.id, name="  ", cue="addressed")
    expect_violation(session, evidence, "ck_name_evidence_name_not_blank")


def test_bge_m3_embeddings_must_have_1024_dimensions(session: Session) -> None:
    segment = make_segment(session, make_recording(session, make_device(session)))
    embedding = TextEmbedding(segment_id=segment.id, model="bge-m3", embedding=unit_vector(3, 0))
    expect_violation(session, embedding, "ck_text_embeddings_bge_m3_dimensions")


def test_bge_m3_embedding_with_1024_dimensions_is_accepted(session: Session) -> None:
    segment = make_segment(session, make_recording(session, make_device(session)))
    embedding = TextEmbedding(segment_id=segment.id, model="bge-m3", embedding=unit_vector(1024, 5))
    session.add(embedding)
    session.commit()
    session.refresh(embedding)
    assert embedding.dimensions == 1024
    assert len(embedding.embedding) == 1024


def test_other_models_may_use_any_dimension(session: Session) -> None:
    segment = make_segment(session, make_recording(session, make_device(session)))
    session.add_all(
        [
            TextEmbedding(segment_id=segment.id, model="small-model", embedding=unit_vector(384, 1)),
            TextEmbedding(segment_id=segment.id, model="large-model", embedding=unit_vector(1536, 1)),
        ]
    )
    session.commit()
    assert sorted(
        row.dimensions for row in session.query(TextEmbedding).filter(TextEmbedding.segment_id == segment.id)
    ) == [384, 1536]


def test_one_embedding_per_segment_and_model(session: Session) -> None:
    segment = make_segment(session, make_recording(session, make_device(session)))
    session.add(TextEmbedding(segment_id=segment.id, model="other", embedding=unit_vector(8, 0)))
    session.flush()
    expect_violation(
        session,
        TextEmbedding(segment_id=segment.id, model="other", embedding=unit_vector(8, 1)),
        "uq_text_embeddings_segment_id_model",
    )


def test_embedding_model_name_is_required(session: Session) -> None:
    segment = make_segment(session, make_recording(session, make_device(session)))
    expect_violation(
        session,
        TextEmbedding(segment_id=segment.id, model="", embedding=unit_vector(8, 0)),
        "ck_text_embeddings_model_not_blank",
    )


def test_voice_embeddings_record_their_model_and_dimensions(session: Session) -> None:
    voice = make_voice(session, "Marc")
    first = VoiceEmbedding(voice_id=voice.id, model="speaker-a", embedding=unit_vector(256, 3))
    second = VoiceEmbedding(voice_id=voice.id, model="speaker-b", embedding=unit_vector(512, 3))
    session.add_all([first, second])
    session.commit()
    session.refresh(first)
    session.refresh(second)
    assert (first.model, first.dimensions) == ("speaker-a", 256)
    assert (second.model, second.dimensions) == ("speaker-b", 512)


def test_voice_embedding_model_name_is_required(session: Session) -> None:
    voice = make_voice(session)
    expect_violation(
        session,
        VoiceEmbedding(voice_id=voice.id, model="", embedding=unit_vector(8, 0)),
        "ck_voice_embeddings_model_not_blank",
    )


def test_embedding_vector_values_roundtrip(session: Session) -> None:
    voice = make_voice(session)
    vector = [0.25, -0.5, 0.125, 1.0]
    embedding = VoiceEmbedding(voice_id=voice.id, model="tiny", embedding=vector)
    session.add(embedding)
    session.commit()
    session.expire_all()
    stored = session.get(VoiceEmbedding, embedding.id)
    assert stored is not None
    assert list(stored.embedding) == vector


def test_utterance_may_reference_a_voice_and_segment(session: Session) -> None:
    recording = make_recording(session, make_device(session))
    window = make_window(session, recording)
    utterance = make_utterance(session, window, make_segment(session, recording), make_voice(session, "Marc"))
    session.commit()
    assert utterance.voice_id is not None
    assert utterance.segment_id is not None
