"""The firmware's protocol code (firmware/test_host/pin_sim.c) behind the FakePin interface, for conformance tests."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from relay import protocol as p
from relay.fake_pin import Outbox

FIRMWARE = Path(__file__).resolve().parents[2] / "firmware"
C = FIRMWARE / "components"
SOURCES = [
    C / "ble_proto" / "mr_proto.c",
    C / "chunkbuf" / "mr_chunkbuf.c",
    C / "chunker" / "mr_chunker.c",
    C / "adpcm" / "ima_adpcm.c",
    C / "crc32" / "mr_crc32.c",
    FIRMWARE / "test_host" / "pin_sim.c",
]
INCLUDES = [f"-I{C / name / 'include'}" for name in ("ble_proto", "chunkbuf", "chunker", "adpcm", "crc32")]


def build_pin_sim(out_dir: Path) -> Path | None:
    """Compile pin_sim with gcc; None when gcc is missing."""
    if shutil.which("gcc") is None:
        return None
    exe = out_dir / "pin_sim"
    cmd = ["gcc", "-O2", "-Wall", "-Werror", "-std=c11", "-D_DEFAULT_SOURCE", *INCLUDES, *map(str, SOURCES)]
    subprocess.run([*cmd, "-o", str(exe)], check=True)
    return exe


class CPin:
    """Same methods as FakePin, answered by the C code."""

    def __init__(self, exe: Path, *, capacity_chunks: int = 8, mtu: int = p.PREFERRED_MTU) -> None:
        self.capacity_chunks = capacity_chunks
        self.sleep_s: int | None = None
        self._proc = subprocess.Popen(
            [str(exe), str(capacity_chunks), str(mtu)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )

    def close(self) -> None:
        if self._proc.stdin:
            self._proc.stdin.close()
        self._proc.wait(timeout=5)

    def _ask(self, line: str) -> list[tuple[str, str]]:
        assert self._proc.stdin is not None
        assert self._proc.stdout is not None
        self._proc.stdin.write(line + "\n")
        self._proc.stdin.flush()
        answer = []
        while (reply := self._proc.stdout.readline().rstrip("\n")) != "end":
            if not reply:
                raise RuntimeError(f"pin_sim exited while answering {line[:40]!r}")
            tag, _, value = reply.partition(" ")
            if tag == "error":
                raise RuntimeError(f"pin_sim: {value}")
            answer.append((tag, value))
        return answer

    def record(self, payload: bytes, n_samples: int, codec: p.Codec = p.Codec.IMA_ADPCM_256) -> p.Chunk | None:
        assert codec is p.Codec.IMA_ADPCM_256
        ((tag, value),) = self._ask(f"record {n_samples} {payload.hex()}")
        if tag == "none":
            return None
        return p.Chunk(p.ChunkHeader.unpack(bytes.fromhex(value)), payload)

    def capture_overflow(self) -> None:
        self._ask("overflow")

    def status(self) -> p.Status:
        ((_, value),) = self._ask("status")
        return p.Status.unpack(bytes.fromhex(value))

    def write_control(self, request: bytes) -> Outbox:
        out = Outbox()
        for tag, value in self._ask(f"write {request.hex() or '-'}"):
            if tag == "control":
                out.control.append(bytes.fromhex(value))
            elif tag == "data":
                out.data.append(bytes.fromhex(value))
            elif tag == "sleep":
                self.sleep_s = int(value)
        return out
