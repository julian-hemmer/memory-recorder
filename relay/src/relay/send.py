"""`relay send`: play the part of a pin with an audio file, to test the server without hardware.

ffmpeg decodes the file as a stream, so a full day does not have to fit in RAM and no decoded audio touches the disk.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Callable
from pathlib import Path

from .adpcm import BLOCK_SAMPLES, Encoder
from .forward import Forwarder
from .protocol import Chunk, Codec

SAMPLE_RATE = 16_000
SAMPLE_BYTES = 2
CHUNK_SAMPLES = 317 * BLOCK_SAMPLES  # 10.005 s, the firmware's default chunk


class SendError(Exception):
    """The file was not sent, or not completely."""


def _url(path: Path) -> str:
    return f"file:{path}"  # otherwise ffmpeg reads "10:30.m4a" as a protocol name


async def _start(program: str, *args: str) -> asyncio.subprocess.Process:
    try:
        return await asyncio.create_subprocess_exec(
            program, *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE
        )
    except FileNotFoundError as exc:
        raise SendError(f"{program} is not installed") from exc


async def duration_ms(path: Path) -> int:
    """Length of the recording, as its container declares it."""
    show = ("-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1")
    process = await _start("ffprobe", "-v", "error", *show, "-i", _url(path))
    out, _ = await process.communicate()
    if process.returncode:
        raise SendError(f"ffprobe cannot read {path}")
    try:
        return round(float(out) * 1000)
    except ValueError as exc:  # "N/A": raw or streamed formats
        raise SendError(f"{path} does not say how long it is: give its start time with --start") from exc


async def decode(path: Path) -> AsyncGenerator[bytes]:
    """16 kHz mono s16le, CHUNK_SAMPLES at a time; the last piece is shorter. Close it (aclosing) to stop ffmpeg."""
    output = ("-map", "0:a:0", "-f", "s16le", "-ac", "1", "-ar", str(SAMPLE_RATE), "-")
    process = await _start("ffmpeg", "-nostdin", "-v", "error", "-i", _url(path), *output)
    assert process.stdout is not None
    try:
        while True:
            try:
                yield await process.stdout.readexactly(CHUNK_SAMPLES * SAMPLE_BYTES)
            except asyncio.IncompleteReadError as end:
                if end.partial:
                    yield end.partial
                break
        if await process.wait():
            raise SendError(f"ffmpeg could not decode all of {path}")
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()


async def file_chunks(path: Path, *, boot_id: int, codec: Codec) -> AsyncGenerator[Chunk]:
    """The chunks a pin would have made, had it booted with the first sample of the file."""
    encoder = Encoder()
    async with contextlib.aclosing(decode(path)) as pieces:
        seq = 0
        async for pcm in pieces:
            yield Chunk.build(
                boot_id=boot_id,
                seq=seq,
                start_uptime_ms=seq * CHUNK_SAMPLES * 1000 // SAMPLE_RATE,
                n_samples=len(pcm) // SAMPLE_BYTES,
                payload=encoder.encode(pcm) if codec is Codec.IMA_ADPCM_256 else pcm,
                codec=codec,
                sample_rate=SAMPLE_RATE,
            )
            seq += 1


async def send_file(
    forwarder: Forwarder,
    path: Path,
    *,
    device_id: str,
    boot_id: int,
    start_epoch_ms: int,
    codec: Codec = Codec.IMA_ADPCM_256,
    on_sent: Callable[[Chunk, int], None] = lambda chunk, start_ms: None,
) -> int:
    """Send the whole file and return the number of chunks. `on_sent` gets each settled chunk and its epoch ms.

    Stops at the first chunk the server refuses or discards: unlike a pin, the file is still there to send again.
    """
    sent = 0
    async with contextlib.aclosing(file_chunks(path, boot_id=boot_id, codec=codec)) as chunks:
        async for chunk in chunks:
            chunk_ms = start_epoch_ms + chunk.header.start_uptime_ms
            commands = await forwarder.forward(chunk, device_id=device_id, start_epoch_ms=chunk_ms)
            if commands is None:
                raise SendError(f"the server refused chunk {chunk.header.seq}")
            if commands.mute:
                raise SendError(f"{device_id} is muted on the server, which discards its audio")
            sent += 1
            on_sent(chunk, chunk_ms)
    if not sent:
        raise SendError(f"no audio in {path}")
    return sent
