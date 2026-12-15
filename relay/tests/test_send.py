"""`relay send`: real ffmpeg, mock server. The ADPCM is compared with the firmware's C chunker."""

from __future__ import annotations

import io
import math
import random
import shutil
import struct
import subprocess
import wave
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from relay import cli
from relay import protocol as p
from relay.adpcm import Encoder
from relay.forward import Unauthorized
from relay.send import CHUNK_SAMPLES, SendError, duration_ms, file_chunks, send_file

from .test_firmware_chunker import chunk_stdin, run
from .test_forward import Server, ok

__all__ = ["chunk_stdin"]  # a fixture

BOOT_ID = 0xDEADBEEF
START_MS = 1_765_000_000_000

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not available")


def tone(n_samples: int) -> bytes:
    """The same signal as test_firmware_chunker.run."""
    return b"".join(struct.pack("<h", round(9000 * math.sin(2 * math.pi * 440 * i / 16000))) for i in range(n_samples))


def write_wav(path: Path, pcm: bytes, *, rate: int = 16_000, channels: int = 1) -> Path:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm)
    path.write_bytes(buffer.getvalue())
    return path


async def collect(path: Path, codec: p.Codec) -> list[p.Chunk]:
    return [chunk async for chunk in file_chunks(path, boot_id=BOOT_ID, codec=codec)]


@needs_ffmpeg
async def test_adpcm_chunks_are_those_of_the_firmware(tmp_path: Path, chunk_stdin: Path) -> None:
    n_samples = 2 * CHUNK_SAMPLES + 1234
    expected = run(chunk_stdin, n_samples, blocks_per_chunk=317)
    chunks = await collect(write_wav(tmp_path / "tone.wav", tone(n_samples)), p.Codec.IMA_ADPCM_256)
    assert [c.payload for c in chunks] == [c.payload for c in expected]
    # the C tool starts its clock at 5000 ms
    assert [c.header.start_uptime_ms + 5000 for c in chunks] == [c.header.start_uptime_ms for c in expected]
    assert [(c.header.seq, c.header.n_samples) for c in chunks] == [(0, 160_085), (1, 160_085), (2, 1234)]


def test_loud_noise_is_encoded_like_the_firmware(chunk_stdin: Path) -> None:
    """Full-scale jumps reach every clamp of the encoder."""
    rng = random.Random(1)
    pcm = struct.pack("<20000h", *(rng.choice((-32768, 32767, rng.randint(-32768, 32767), 0)) for _ in range(20000)))
    stream = subprocess.run([str(chunk_stdin), "1", "317"], input=pcm, stdout=subprocess.PIPE, check=True).stdout
    assert Encoder().encode(pcm) == stream[p.ChunkHeader.SIZE :]


@needs_ffmpeg
async def test_pcm_chunks_carry_the_samples_unchanged(tmp_path: Path) -> None:
    pcm = tone(CHUNK_SAMPLES + 10)
    chunks = await collect(write_wav(tmp_path / "tone.wav", pcm), p.Codec.PCM_S16LE)
    assert b"".join(c.payload for c in chunks) == pcm
    assert [c.header.n_samples for c in chunks] == [CHUNK_SAMPLES, 10]


@needs_ffmpeg
async def test_other_formats_are_converted(tmp_path: Path) -> None:
    path = write_wav(tmp_path / "10:30 stereo.wav", bytes(48_000 * 2 * 2 * 3), rate=48_000, channels=2)
    (chunk,) = await collect(path, p.Codec.PCM_S16LE)
    assert chunk.header.sample_rate == 16_000
    assert chunk.header.n_samples == 3 * 16_000
    assert await duration_ms(path) == 3000


@needs_ffmpeg
async def test_chunks_are_sent_with_their_own_start_time(tmp_path: Path) -> None:
    path = write_wav(tmp_path / "tone.wav", tone(2 * CHUNK_SAMPLES))
    server = Server(httpx.ConnectError("down"), ok(dup=True))
    sent = await send_file(server.forwarder(), path, device_id="pin-file", boot_id=BOOT_ID, start_epoch_ms=START_MS)
    assert sent == 2
    assert server.seqs == [0, 0, 1]
    last = server.requests[-1].headers
    assert (last["X-Device-Id"], last["X-Boot-Id"], last["X-Codec"]) == ("pin-file", "deadbeef", "ima_adpcm_256")
    assert last["X-Start-Ms"] == str(START_MS + 10_005)


@needs_ffmpeg
@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx.Response(400), SendError),
        (ok(accepted=False, mute=True), SendError),
        (httpx.Response(401), Unauthorized),
    ],
)
async def test_stops_at_the_first_chunk_that_is_not_stored(
    tmp_path: Path, answer: httpx.Response, error: type[Exception]
) -> None:
    path = write_wav(tmp_path / "tone.wav", bytes(4 * CHUNK_SAMPLES * 2))
    server = Server(ok(), answer)
    with pytest.raises(error):
        await send_file(server.forwarder(), path, device_id="pin-file", boot_id=BOOT_ID, start_epoch_ms=START_MS)
    assert server.seqs == [0, 1]


@needs_ffmpeg
async def test_files_without_audio_are_errors(tmp_path: Path) -> None:
    text = tmp_path / "notes.txt"
    text.write_text("not audio")
    empty = write_wav(tmp_path / "empty.wav", b"")
    for path in (text, empty):
        with pytest.raises(SendError):
            await send_file(Server().forwarder(), path, device_id="d", boot_id=1, start_epoch_ms=START_MS)


async def test_missing_ffmpeg_is_explained(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(SendError, match="ffprobe is not installed"):
        await duration_ms(tmp_path / "x.wav")


def test_send_arguments() -> None:
    args = cli.build_parser().parse_args(["send", "a.m4a", "--start", "2026-12-15T09:30", "--boot-id", "0000002a"])
    assert args.start == datetime(2026, 12, 15, 9, 30).timestamp() * 1000  # local time
    assert (args.boot_id, args.codec, args.server) == (42, "ima_adpcm_256", "http://127.0.0.1:8000")
    args = cli.build_parser().parse_args(["send", "a.m4a", "--start", "2026-12-15T09:30:00.250+01:00"])
    assert args.start == 1_797_323_400_250


@pytest.mark.parametrize(
    "option", [["--start", "yesterday"], ["--boot-id", "2A"], ["--codec", "opus"], ["--server", "localhost:8000"]]
)
def test_bad_send_arguments(option: list[str]) -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["send", "a.m4a", *option])


def test_send_needs_the_token(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv("RELAY_TOKEN", raising=False)
    assert cli.main(["send", "a.m4a"]) == 1
    assert "RELAY_TOKEN" in capsys.readouterr().err
