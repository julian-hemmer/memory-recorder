import struct
import zlib

import pytest

from relay import protocol as p


def test_uuids_match_the_spec() -> None:
    assert p.SERVICE_UUID == "4d520001-66ae-4c5e-a428-0a139dadbf9c"
    assert p.CONTROL_UUID == "4d520002-66ae-4c5e-a428-0a139dadbf9c"
    assert p.DATA_UUID == "4d520003-66ae-4c5e-a428-0a139dadbf9c"
    assert p.STATUS_UUID == "4d520004-66ae-4c5e-a428-0a139dadbf9c"


def test_status_layout() -> None:
    status = p.Status(1, p.State.MUTED, 3900, 0xDEADBEEF, 123_456, 40, 51, 12, 100, 3, (0, 2, 1))
    raw = status.pack()
    assert len(raw) == p.Status.SIZE == 36
    # offsets from docs/protocol/ble.md
    assert raw[0] == 1
    assert raw[1] == 1
    assert struct.unpack_from("<H", raw, 2)[0] == 3900
    assert struct.unpack_from("<I", raw, 4)[0] == 0xDEADBEEF
    assert struct.unpack_from("<Q", raw, 8)[0] == 123_456
    assert struct.unpack_from("<IIHHI", raw, 16) == (40, 51, 12, 100, 3)
    assert tuple(raw[32:35]) == (0, 2, 1)
    assert raw[35] == 0
    assert p.Status.unpack(raw) == status
    assert p.Status.unpack(raw + b"\x00\x00") == status  # a longer Status from newer firmware is fine


def test_status_too_short() -> None:
    with pytest.raises(p.ProtocolError):
        p.Status.unpack(b"\x01" * 35)


def test_chunk_header_layout() -> None:
    chunk = p.Chunk.build(
        boot_id=7, seq=40, start_uptime_ms=10_000, n_samples=505, payload=b"\x01" * 256, flags=p.ChunkFlags.GAP_BEFORE
    )
    raw = chunk.header.pack()
    assert len(raw) == p.ChunkHeader.SIZE == 32
    assert struct.unpack_from("<IIQII", raw, 0) == (7, 40, 10_000, 505, 256)
    assert raw[24] == p.Codec.IMA_ADPCM_256
    assert raw[25] == 1
    assert struct.unpack_from("<HI", raw, 26) == (16_000, zlib.crc32(b"\x01" * 256))
    assert p.ChunkHeader.unpack(raw) == chunk.header


@pytest.mark.parametrize("mtu", [64, 185, 247, 517])
def test_frames_round_trip(mtu: int) -> None:
    payload = bytes(range(256)) * 317  # 10 s of ADPCM
    chunk = p.Chunk.build(boot_id=1, seq=9, start_uptime_ms=0, n_samples=317 * 505, payload=payload)
    frames = p.split_frames(chunk, mtu)
    assert all(len(f) <= mtu - 3 for f in frames)
    assembler = p.ChunkAssembler(seq=9, n_frames=len(frames))
    for frame in reversed(frames):  # order does not matter
        assembler.add(frame)
    assembler.add(frames[0])  # duplicates are ignored
    assert assembler.chunk() == chunk


def test_ten_second_chunk_at_mtu_247_is_342_frames() -> None:
    chunk = p.Chunk.build(boot_id=1, seq=40, start_uptime_ms=0, n_samples=317 * 505, payload=b"\0" * 317 * 256)
    assert len(p.split_frames(chunk, 247)) == 342  # the example in docs/protocol/ble.md


def test_assembler_detects_missing_frames_and_bad_crc() -> None:
    chunk = p.Chunk.build(boot_id=1, seq=3, start_uptime_ms=0, n_samples=505 * 4, payload=b"\x55" * 1024)
    frames = p.split_frames(chunk, 247)
    assembler = p.ChunkAssembler(seq=3, n_frames=len(frames))
    for frame in frames[:-1]:
        assembler.add(frame)
    assert assembler.missing() == [len(frames) - 1]
    with pytest.raises(p.ProtocolError, match="missing"):
        assembler.chunk()

    corrupted = bytearray(frames[-1])
    corrupted[-1] ^= 0xFF
    assembler.add(bytes(corrupted))
    with pytest.raises(p.ProtocolError, match="CRC"):
        assembler.chunk()


def test_assembler_rejects_other_seq() -> None:
    chunk = p.Chunk.build(boot_id=1, seq=4, start_uptime_ms=0, n_samples=505, payload=b"\0" * 256)
    with pytest.raises(p.ProtocolError):
        p.ChunkAssembler(seq=5, n_frames=2).add(p.split_frames(chunk, 247)[0])


def test_mtu_below_minimum() -> None:
    with pytest.raises(p.ProtocolError):
        p.frame_capacity(23)


def test_requests() -> None:
    assert p.get_request(40) == b"\x10\x28\x00\x00\x00"
    assert p.ack_request(40) == b"\x11\x28\x00\x00\x00"
    assert p.mute_request(True) == b"\x20\x01"
    assert p.sleep_request(3600) == b"\x21\x10\x0e\x00\x00"
    with pytest.raises(ValueError, match="sleep must be"):
        p.sleep_request(0)


def test_response() -> None:
    resp = p.Response.unpack(b"\x90\x00" + struct.pack("<II", 40, 342))
    assert resp.opcode is p.Opcode.GET
    assert resp.result is p.Result.OK
    assert resp.get_params() == (40, 342)
    assert p.Response.unpack(b"\x91\x01").result is p.Result.NOT_FOUND
    with pytest.raises(p.ProtocolError):
        p.Response.unpack(b"\x10\x00")


def test_chunk_time_mapping() -> None:
    status = p.Status(
        1,
        p.State.RECORDING,
        0,
        1,
        uptime_ms=600_000,
        oldest_seq=0,
        newest_seq=0,
        ready_chunks=0,
        capacity_chunks=0,
        dropped_chunks=0,
        firmware_version=(0, 0, 0),
    )
    # a chunk that started 5 minutes before the Status was produced
    assert p.chunk_start_epoch_ms(300_000, status, 1_765_185_600_000) == 1_765_185_300_000


def test_device_id() -> None:
    assert p.device_id("D4:F9:8D:A1:B2:C3") == "pin-a1b2c3"
    with pytest.raises(ValueError, match="not a BLE address"):
        p.device_id("nope")


def test_codec_ingest_names() -> None:
    assert p.Codec.IMA_ADPCM_256.ingest_name == "ima_adpcm_256"
    assert p.Codec.PCM_S16LE.ingest_name == "pcm_s16le"
