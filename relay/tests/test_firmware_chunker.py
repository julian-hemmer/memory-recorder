"""The firmware's C chunker must produce chunks that the relay's parser reads back exactly (docs/protocol/ble.md)."""

import math
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from relay import protocol as p

FIRMWARE = Path(__file__).resolve().parents[2] / "firmware"
COMPONENTS = FIRMWARE / "components"
BLOCK_SAMPLES = 505
BLOCK_BYTES = 256


@pytest.fixture(scope="module")
def chunk_stdin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if shutil.which("gcc") is None:
        pytest.skip("gcc not available")
    exe = tmp_path_factory.mktemp("chunker") / "chunk_stdin"
    sources = [
        COMPONENTS / "chunker" / "mr_chunker.c",
        COMPONENTS / "adpcm" / "ima_adpcm.c",
        COMPONENTS / "crc32" / "mr_crc32.c",
        FIRMWARE / "test_host" / "chunk_stdin.c",
    ]
    includes = [f"-I{COMPONENTS / name / 'include'}" for name in ("chunker", "adpcm", "crc32")]
    subprocess.run(["gcc", "-O2", "-Wall", "-Werror", *includes, *map(str, sources), "-o", str(exe)], check=True)
    return exe


def run(exe: Path, n_samples: int, blocks_per_chunk: int, gap_at: int | None = None) -> list[p.Chunk]:
    pcm = b"".join(struct.pack("<h", round(9000 * math.sin(2 * math.pi * 440 * i / 16000))) for i in range(n_samples))
    args = [str(exe), "0xDEADBEEF", str(blocks_per_chunk)] + ([str(gap_at)] if gap_at is not None else [])
    stream = subprocess.run(args, input=pcm, stdout=subprocess.PIPE, check=True).stdout
    chunks = []
    while stream:
        header = p.ChunkHeader.unpack(stream)
        payload = stream[p.ChunkHeader.SIZE : p.ChunkHeader.SIZE + header.payload_len]
        assert len(payload) == header.payload_len
        chunk = p.Chunk(header, payload)
        # the relay would rebuild exactly the same bytes from the fields: layout and CRC agree
        rebuilt = p.Chunk.build(
            boot_id=header.boot_id,
            seq=header.seq,
            start_uptime_ms=header.start_uptime_ms,
            n_samples=header.n_samples,
            payload=payload,
            codec=header.codec,
            flags=header.flags,
            sample_rate=header.sample_rate,
        )
        assert rebuilt.stream() == chunk.stream()
        chunks.append(chunk)
        stream = stream[p.ChunkHeader.SIZE + header.payload_len :]
    return chunks


def test_full_and_partial_chunks(chunk_stdin: Path) -> None:
    per_chunk = 4 * BLOCK_SAMPLES
    chunks = run(chunk_stdin, 2 * per_chunk + 100, blocks_per_chunk=4)
    assert [c.header.seq for c in chunks] == [0, 1, 2]
    assert [c.header.n_samples for c in chunks] == [per_chunk, per_chunk, 100]
    assert [c.header.payload_len for c in chunks] == [4 * BLOCK_BYTES, 4 * BLOCK_BYTES, BLOCK_BYTES]
    assert [c.header.start_uptime_ms for c in chunks] == [5000, 5000 + per_chunk * 1000 // 16000, 5000 + 252]
    for c in chunks:
        assert c.header.boot_id == 0xDEADBEEF
        assert c.header.codec is p.Codec.IMA_ADPCM_256
        assert c.header.sample_rate == 16000
        assert c.header.flags == p.ChunkFlags.NONE


def test_default_chunk_is_about_ten_seconds(chunk_stdin: Path) -> None:
    chunks = run(chunk_stdin, 317 * BLOCK_SAMPLES, blocks_per_chunk=317)
    assert len(chunks) == 1
    assert chunks[0].header.n_samples == 160_085  # 10.005 s
    assert chunks[0].header.payload_len == 81_152


def test_gap_closes_the_chunk_and_flags_the_next(chunk_stdin: Path) -> None:
    chunks = run(chunk_stdin, 3 * 4 * BLOCK_SAMPLES, blocks_per_chunk=4, gap_at=3200)
    assert [c.header.seq for c in chunks] == list(range(len(chunks)))
    # chunk 0 is full (2020 samples); the gap at sample 3200 closes chunk 1 early
    assert [c.header.n_samples for c in chunks[:2]] == [2020, 3200 - 2020]
    assert [c.header.flags for c in chunks[:2]] == [p.ChunkFlags.NONE, p.ChunkFlags.NONE]
    assert chunks[2].header.flags == p.ChunkFlags.GAP_BEFORE
    assert chunks[2].header.start_uptime_ms == 5000 + 700 + 200  # read at sample 3200 = 200 ms, 700 ms lost
    assert all(c.header.flags == p.ChunkFlags.NONE for c in chunks[3:])
    assert sum(c.header.n_samples for c in chunks) == 3 * 4 * BLOCK_SAMPLES


def test_chunks_split_into_data_frames(chunk_stdin: Path) -> None:
    chunk = run(chunk_stdin, 317 * BLOCK_SAMPLES, blocks_per_chunk=317)[0]
    frames = p.split_frames(chunk, mtu=247)
    assembler = p.ChunkAssembler(chunk.header.seq, len(frames))
    for frame in reversed(frames):
        assembler.add(frame)
    assert assembler.chunk() == chunk
