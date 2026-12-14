"""A whole relay session against the fake pin, at the byte level."""

from relay import protocol as p
from relay.fake_pin import FakePin

ADPCM_10S = b"\x00" * 317 * 256
SAMPLES_10S = 317 * 505


def download(pin: FakePin, from_seq: int) -> p.Chunk | None:
    out = pin.write_control(p.get_request(from_seq))
    response = p.Response.unpack(out.control[0])
    if response.result is p.Result.NOT_FOUND:
        return None
    seq, n_frames = response.get_params()
    assembler = p.ChunkAssembler(seq, n_frames)
    for frame in out.data:
        assembler.add(frame)
    return assembler.chunk()


def test_get_ack_loop_downloads_everything_in_order() -> None:
    pin = FakePin()
    for _ in range(3):
        pin.record(ADPCM_10S, SAMPLES_10S)
    status = p.Status.unpack(pin.status().pack())
    assert (status.oldest_seq, status.newest_seq, status.ready_chunks) == (0, 2, 3)

    received = []
    next_seq = status.oldest_seq
    while (chunk := download(pin, next_seq)) is not None:
        received.append(chunk.header.seq)
        ack = p.Response.unpack(pin.write_control(p.ack_request(chunk.header.seq)).control[0])
        assert ack.result is p.Result.OK
        next_seq = chunk.header.seq + 1
    assert received == [0, 1, 2]
    assert pin.status().ready_chunks == 0


def test_chunk_stays_until_acked() -> None:
    pin = FakePin()
    pin.record(ADPCM_10S, SAMPLES_10S)
    first = download(pin, 0)
    again = download(pin, 0)  # e.g. the relay restarted before the server answered
    assert first == again


def test_full_buffer_drops_oldest_and_keeps_numbering() -> None:
    pin = FakePin(capacity_chunks=2)
    for _ in range(4):
        pin.record(ADPCM_10S, SAMPLES_10S)
    status = pin.status()
    assert (status.oldest_seq, status.newest_seq, status.dropped_chunks) == (2, 3, 2)
    chunk = download(pin, 0)
    assert chunk is not None
    assert chunk.header.seq == 2
    assert not chunk.header.flags & p.ChunkFlags.GAP_BEFORE


def test_capture_overflow_flags_the_next_chunk() -> None:
    pin = FakePin()
    pin.record(ADPCM_10S, SAMPLES_10S)
    pin.capture_overflow()
    flagged = pin.record(ADPCM_10S, SAMPLES_10S)
    after = pin.record(ADPCM_10S, SAMPLES_10S)
    assert flagged is not None
    assert flagged.header.flags & p.ChunkFlags.GAP_BEFORE
    assert after is not None
    assert not after.header.flags & p.ChunkFlags.GAP_BEFORE


def test_uptime_advances_with_audio() -> None:
    pin = FakePin()
    a = pin.record(ADPCM_10S, SAMPLES_10S)
    b = pin.record(ADPCM_10S, SAMPLES_10S)
    assert a is not None
    assert b is not None
    assert b.header.start_uptime_ms - a.header.start_uptime_ms == SAMPLES_10S * 1000 // 16_000


def test_mute_stops_recording() -> None:
    pin = FakePin()
    pin.write_control(p.mute_request(True))
    assert pin.status().state is p.State.MUTED
    assert pin.record(ADPCM_10S, SAMPLES_10S) is None
    pin.write_control(p.mute_request(False))
    assert pin.record(ADPCM_10S, SAMPLES_10S) is not None


def test_sleep_and_bad_requests() -> None:
    pin = FakePin()
    assert p.Response.unpack(pin.write_control(p.sleep_request(60)).control[0]).result is p.Result.OK
    assert pin.sleep_s == 60
    assert pin.status().state is p.State.GOING_TO_SLEEP
    assert p.Response.unpack(pin.write_control(b"\x10\x01").control[0]).result is p.Result.BAD_REQUEST
    assert pin.write_control(b"\x7f").control[0] == b"\xff\x02"
    assert p.Response.unpack(pin.write_control(p.ack_request(99)).control[0]).result is p.Result.NOT_FOUND
