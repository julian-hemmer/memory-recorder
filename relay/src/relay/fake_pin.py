"""An in-memory pin that follows docs/protocol/ble.md, for tests and demos without hardware.

It keeps a ring buffer of chunks like the firmware does: when it is full the oldest chunk is overwritten and
counted in `dropped_chunks` (the relay and the server see a missing seq). `capture_overflow()` simulates audio lost
inside the pin, which sets GAP_BEFORE on the next chunk.
"""

from __future__ import annotations

import struct
from collections import OrderedDict
from dataclasses import dataclass, field

from .protocol import (
    MAX_SLEEP_S,
    PREFERRED_MTU,
    PROTOCOL_VERSION,
    Chunk,
    ChunkFlags,
    Codec,
    Opcode,
    Response,
    Result,
    State,
    Status,
    split_frames,
)


@dataclass
class Outbox:
    """What the pin sends in reply to a Control write, in order."""

    control: list[bytes] = field(default_factory=list)  # indications on Control
    data: list[bytes] = field(default_factory=list)  # notifications on Data


class FakePin:
    def __init__(
        self,
        *,
        boot_id: int = 0x3F9A01C2,
        capacity_chunks: int = 8,
        mtu: int = PREFERRED_MTU,
        firmware_version: tuple[int, int, int] = (0, 0, 0),
    ) -> None:
        self.boot_id = boot_id
        self.capacity_chunks = capacity_chunks
        self.mtu = mtu
        self.firmware_version = firmware_version
        self.uptime_ms = 0
        self.state = State.RECORDING
        self.battery_mv = 0
        self.dropped_chunks = 0
        self.sleep_s: int | None = None
        self._next_seq = 0
        self._gap_pending = False
        self._buffer: OrderedDict[int, Chunk] = OrderedDict()

    # -- recording side -----------------------------------------------------------------------------------------

    def record(self, payload: bytes, n_samples: int, codec: Codec = Codec.IMA_ADPCM_256) -> Chunk | None:
        """Close a chunk of audio recorded now. Returns it, or None when muted (nothing is recorded)."""
        if self.state != State.RECORDING:
            return None
        duration_ms = n_samples * 1000 // 16_000
        flags = ChunkFlags.GAP_BEFORE if self._gap_pending else ChunkFlags.NONE
        chunk = Chunk.build(
            boot_id=self.boot_id,
            seq=self._next_seq,
            start_uptime_ms=self.uptime_ms,
            n_samples=n_samples,
            payload=payload,
            codec=codec,
            flags=flags,
        )
        self.uptime_ms += duration_ms
        self._next_seq += 1
        self._gap_pending = False
        if len(self._buffer) >= self.capacity_chunks:
            self._buffer.popitem(last=False)
            self.dropped_chunks += 1
        self._buffer[chunk.header.seq] = chunk
        return chunk

    def capture_overflow(self) -> None:
        """Audio was lost before the next chunk (e.g. an I2S DMA overflow)."""
        self._gap_pending = True

    # -- BLE side -----------------------------------------------------------------------------------------------

    def status(self) -> Status:
        seqs = list(self._buffer)
        return Status(
            protocol_version=PROTOCOL_VERSION,
            state=self.state,
            battery_mv=self.battery_mv,
            boot_id=self.boot_id,
            uptime_ms=self.uptime_ms,
            oldest_seq=seqs[0] if seqs else 0,
            newest_seq=seqs[-1] if seqs else 0,
            ready_chunks=len(seqs),
            capacity_chunks=self.capacity_chunks,
            dropped_chunks=self.dropped_chunks,
            firmware_version=self.firmware_version,
        )

    def write_control(self, request: bytes) -> Outbox:
        out = Outbox()
        if not request:
            out.control.append(bytes([0x80, Result.BAD_REQUEST]))
            return out
        try:
            opcode = Opcode(request[0])
        except ValueError:
            out.control.append(bytes([request[0] | 0x80, Result.BAD_REQUEST]))
            return out
        params = request[1:]

        if opcode is Opcode.GET and len(params) == 4:
            (from_seq,) = struct.unpack("<I", params)
            chunk = next((c for seq, c in self._buffer.items() if seq >= from_seq), None)
            if chunk is None:
                out.control.append(Response(opcode, Result.NOT_FOUND).pack())
            else:
                frames = split_frames(chunk, self.mtu)
                out.control.append(
                    Response(opcode, Result.OK, struct.pack("<II", chunk.header.seq, len(frames))).pack()
                )
                out.data.extend(frames)
        elif opcode is Opcode.ACK and len(params) == 4:
            (seq,) = struct.unpack("<I", params)
            found = self._buffer.pop(seq, None) is not None
            out.control.append(Response(opcode, Result.OK if found else Result.NOT_FOUND).pack())
        elif opcode is Opcode.MUTE and len(params) == 1:
            self.state = State.MUTED if params[0] else State.RECORDING
            out.control.append(Response(opcode, Result.OK).pack())
        elif opcode is Opcode.SLEEP and len(params) == 4:
            (seconds,) = struct.unpack("<I", params)
            if 1 <= seconds <= MAX_SLEEP_S:
                self.sleep_s = seconds
                self.state = State.GOING_TO_SLEEP
                out.control.append(Response(opcode, Result.OK).pack())
            else:
                out.control.append(Response(opcode, Result.BAD_REQUEST).pack())
        else:
            out.control.append(Response(opcode, Result.BAD_REQUEST).pack())
        return out
