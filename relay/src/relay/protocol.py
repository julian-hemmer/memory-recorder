"""BLE protocol between the pin and a relay: docs/protocol/ble.md, implemented in Python.

This module is the executable reference of that document: the relay uses it, the fake pin uses it, and the
firmware and phone implementations are checked against the same byte layouts. Everything is little-endian.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from enum import IntEnum, IntFlag

PROTOCOL_VERSION = 1


def _uuid(short: int) -> str:
    return f"4d52{short:04x}-66ae-4c5e-a428-0a139dadbf9c"


SERVICE_UUID = _uuid(0x0001)
CONTROL_UUID = _uuid(0x0002)
DATA_UUID = _uuid(0x0003)
STATUS_UUID = _uuid(0x0004)

PREFERRED_MTU = 247
MIN_MTU = 64
ATT_OVERHEAD = 3


class ProtocolError(ValueError):
    """Bytes that do not follow docs/protocol/ble.md."""


class State(IntEnum):
    RECORDING = 0
    MUTED = 1
    GOING_TO_SLEEP = 2


class Codec(IntEnum):
    PCM_S16LE = 0
    IMA_ADPCM_256 = 1

    @property
    def ingest_name(self) -> str:
        """Name used in the X-Codec header of docs/protocol/ingest.md."""
        return {Codec.PCM_S16LE: "pcm_s16le", Codec.IMA_ADPCM_256: "ima_adpcm_256"}[self]


class ChunkFlags(IntFlag):
    NONE = 0
    GAP_BEFORE = 1


class Opcode(IntEnum):
    GET = 0x10
    ACK = 0x11
    MUTE = 0x20
    SLEEP = 0x21


class Result(IntEnum):
    OK = 0
    NOT_FOUND = 1
    BAD_REQUEST = 2
    BUSY = 3


RESPONSE_BIT = 0x80
MAX_SLEEP_S = 86_400

# ---------------------------------------------------------------------------------------------------------------
# Status


@dataclass(frozen=True)
class Status:
    protocol_version: int
    state: State
    battery_mv: int
    boot_id: int
    uptime_ms: int
    oldest_seq: int
    newest_seq: int
    ready_chunks: int
    capacity_chunks: int
    dropped_chunks: int
    firmware_version: tuple[int, int, int]

    _FORMAT = struct.Struct("<BBHIQIIHHI3Bx")
    SIZE = _FORMAT.size  # 36

    def pack(self) -> bytes:
        return self._FORMAT.pack(
            self.protocol_version,
            self.state,
            self.battery_mv,
            self.boot_id,
            self.uptime_ms,
            self.oldest_seq,
            self.newest_seq,
            self.ready_chunks,
            self.capacity_chunks,
            self.dropped_chunks,
            *self.firmware_version,
        )

    @classmethod
    def unpack(cls, data: bytes) -> Status:
        # Fields added at the end by later firmware are ignored (backward compatible, see "Versioning").
        if len(data) < cls.SIZE:
            raise ProtocolError(f"Status is {len(data)} bytes, expected at least {cls.SIZE}")
        v = cls._FORMAT.unpack_from(data)
        try:
            state = State(v[1])
        except ValueError as exc:
            raise ProtocolError(f"unknown state {v[1]}") from exc
        return cls(v[0], state, v[2], v[3], v[4], v[5], v[6], v[7], v[8], v[9], (v[10], v[11], v[12]))


# ---------------------------------------------------------------------------------------------------------------
# Chunks


@dataclass(frozen=True)
class ChunkHeader:
    boot_id: int
    seq: int
    start_uptime_ms: int
    n_samples: int
    payload_len: int
    codec: Codec
    flags: ChunkFlags
    sample_rate: int
    crc32: int

    _FORMAT = struct.Struct("<IIQIIBBHI")
    SIZE = _FORMAT.size  # 32

    def pack(self) -> bytes:
        return self._FORMAT.pack(
            self.boot_id,
            self.seq,
            self.start_uptime_ms,
            self.n_samples,
            self.payload_len,
            self.codec,
            self.flags,
            self.sample_rate,
            self.crc32,
        )

    @classmethod
    def unpack(cls, data: bytes) -> ChunkHeader:
        if len(data) < cls.SIZE:
            raise ProtocolError(f"chunk header is {len(data)} bytes, expected {cls.SIZE}")
        v = cls._FORMAT.unpack_from(data)
        try:
            codec = Codec(v[5])
        except ValueError as exc:
            raise ProtocolError(f"unknown codec {v[5]}") from exc
        return cls(v[0], v[1], v[2], v[3], v[4], codec, ChunkFlags(v[6]), v[7], v[8])


@dataclass(frozen=True)
class Chunk:
    header: ChunkHeader
    payload: bytes

    @classmethod
    def build(
        cls,
        *,
        boot_id: int,
        seq: int,
        start_uptime_ms: int,
        n_samples: int,
        payload: bytes,
        codec: Codec = Codec.IMA_ADPCM_256,
        flags: ChunkFlags = ChunkFlags.NONE,
        sample_rate: int = 16_000,
    ) -> Chunk:
        header = ChunkHeader(
            boot_id, seq, start_uptime_ms, n_samples, len(payload), codec, flags, sample_rate, crc32(payload)
        )
        return cls(header, payload)

    def stream(self) -> bytes:
        """Header followed by payload: what the Data frames carry."""
        return self.header.pack() + self.payload


def crc32(data: bytes) -> int:
    """IEEE 802.3 CRC-32, as zlib and esp_rom_crc32_le(0, ...) compute it."""
    return zlib.crc32(data) & 0xFFFFFFFF


# ---------------------------------------------------------------------------------------------------------------
# Data frames

FRAME_HEADER = struct.Struct("<IH")


def frame_capacity(mtu: int) -> int:
    """Bytes of chunk stream per Data notification for a negotiated ATT MTU."""
    if mtu < MIN_MTU:
        raise ProtocolError(f"MTU {mtu} is below the minimum {MIN_MTU}")
    return mtu - ATT_OVERHEAD - FRAME_HEADER.size


def split_frames(chunk: Chunk, mtu: int) -> list[bytes]:
    """Pin side: cut a chunk into Data notifications."""
    stream = chunk.stream()
    size = frame_capacity(mtu)
    return [
        FRAME_HEADER.pack(chunk.header.seq, index) + stream[offset : offset + size]
        for index, offset in enumerate(range(0, len(stream), size))
    ]


class ChunkAssembler:
    """Relay side: rebuild one chunk from its Data notifications (any order, duplicates ignored)."""

    def __init__(self, seq: int, n_frames: int) -> None:
        if n_frames < 1:
            raise ProtocolError("a chunk has at least one frame")
        self.seq = seq
        self.n_frames = n_frames
        self._frames: dict[int, bytes] = {}

    def add(self, frame: bytes) -> None:
        if len(frame) <= FRAME_HEADER.size:
            raise ProtocolError("empty Data frame")
        seq, index = FRAME_HEADER.unpack_from(frame)
        if seq != self.seq:
            raise ProtocolError(f"frame for seq {seq} while receiving seq {self.seq}")
        if index >= self.n_frames:
            raise ProtocolError(f"frame index {index} >= n_frames {self.n_frames}")
        self._frames.setdefault(index, frame[FRAME_HEADER.size :])

    @property
    def complete(self) -> bool:
        return len(self._frames) == self.n_frames

    def missing(self) -> list[int]:
        return [i for i in range(self.n_frames) if i not in self._frames]

    def chunk(self) -> Chunk:
        """The checked chunk. Raises ProtocolError if frames are missing, lengths disagree or the CRC is wrong."""
        if not self.complete:
            raise ProtocolError(f"missing frames {self.missing()[:10]}")
        stream = b"".join(self._frames[i] for i in range(self.n_frames))
        header = ChunkHeader.unpack(stream)
        if header.seq != self.seq:
            raise ProtocolError(f"chunk header seq {header.seq} != {self.seq}")
        payload = stream[ChunkHeader.SIZE :]
        if len(payload) != header.payload_len:
            raise ProtocolError(f"payload is {len(payload)} bytes, header says {header.payload_len}")
        if crc32(payload) != header.crc32:
            raise ProtocolError(f"CRC mismatch on seq {self.seq}")
        return Chunk(header, payload)


# ---------------------------------------------------------------------------------------------------------------
# Control


def get_request(from_seq: int) -> bytes:
    return struct.pack("<BI", Opcode.GET, from_seq)


def ack_request(seq: int) -> bytes:
    return struct.pack("<BI", Opcode.ACK, seq)


def mute_request(on: bool) -> bytes:
    return struct.pack("<BB", Opcode.MUTE, int(on))


def sleep_request(seconds: int) -> bytes:
    if not 1 <= seconds <= MAX_SLEEP_S:
        raise ValueError(f"sleep must be 1..{MAX_SLEEP_S} s")
    return struct.pack("<BI", Opcode.SLEEP, seconds)


@dataclass(frozen=True)
class Response:
    opcode: Opcode
    result: Result
    params: bytes = b""

    def pack(self) -> bytes:
        return bytes([self.opcode | RESPONSE_BIT, self.result]) + self.params

    @classmethod
    def unpack(cls, data: bytes) -> Response:
        if len(data) < 2 or not data[0] & RESPONSE_BIT:
            raise ProtocolError(f"not a Control response: {data.hex()}")
        try:
            return cls(Opcode(data[0] & ~RESPONSE_BIT), Result(data[1]), bytes(data[2:]))
        except ValueError as exc:
            raise ProtocolError(f"unknown opcode or result in {data.hex()}") from exc

    def get_params(self) -> tuple[int, int]:
        """(seq, n_frames) of a successful GET response."""
        if self.opcode != Opcode.GET or self.result != Result.OK or len(self.params) != 8:
            raise ProtocolError(f"not a successful GET response: {self}")
        seq, n_frames = struct.unpack("<II", self.params)
        return seq, n_frames


# ---------------------------------------------------------------------------------------------------------------
# Time and identity


def chunk_start_epoch_ms(chunk_start_uptime_ms: int, status: Status, status_received_epoch_ms: int) -> int:
    """Wall-clock time of a chunk's first sample (docs/protocol/ble.md, "Time")."""
    return status_received_epoch_ms - (status.uptime_ms - chunk_start_uptime_ms)


def device_id(ble_address: str) -> str:
    """X-Device-Id for a pin: "pin-" + the last 3 bytes of its BLE address, lower-case hex."""
    parts = ble_address.replace("-", ":").split(":")
    if len(parts) != 6 or not all(len(p) == 2 for p in parts):
        raise ValueError(f"not a BLE address: {ble_address!r}")
    return "pin-" + "".join(parts[3:]).lower()
