"""Download chunks from a real pin over BLE, check them, ACK them: a smoke test of the GATT service.

Run it from the relay's environment (it uses relay.protocol and bleak):

    cd relay && uv run python ../firmware/tools/ble_smoke.py --count 3 -o ../ble.wav

It reads Status, then for each chunk: GET, reassembles the Data frames, checks the length and CRC, prints the
transfer rate, and ACKs it (unless --no-ack). With -o, the ADPCM payloads are written as a WAV (IMA ADPCM) that
ffplay, VLC or sox can play: the audio really went through the pin's buffer and BLE. This is a test tool, not the
relay (issue #12): it does not forward anything to the server.
"""

from __future__ import annotations

import argparse
import asyncio
import struct
import sys
import time
from pathlib import Path

from bleak import BleakClient

from relay import protocol as p
from relay.ble import scan


def write_ima_wav(path: Path, payloads: list[bytes], n_samples: int) -> None:
    """WAV with format 0x11 (IMA ADPCM), 256-byte blocks of 505 samples: the chunk payload format."""
    data = b"".join(payloads)
    fmt = struct.pack("<HHIIHHHH", 0x11, 1, 16000, 16000 * 256 // 505, 256, 4, 2, 505)
    fact = struct.pack("<I", n_samples)
    chunks = [b"fmt " + struct.pack("<I", len(fmt)) + fmt, b"fact" + struct.pack("<I", 4) + fact]
    chunks.append(b"data" + struct.pack("<I", len(data)) + data)
    body = b"WAVE" + b"".join(chunks)
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)


async def session(address: str, count: int, ack: bool, wait_s: float) -> list[p.Chunk]:
    control: asyncio.Queue[bytes] = asyncio.Queue()
    data: asyncio.Queue[bytes] = asyncio.Queue()
    status_q: asyncio.Queue[bytes] = asyncio.Queue()

    async with BleakClient(address) as client:
        acquire = getattr(client._backend, "_acquire_mtu", None)  # BlueZ: learn the negotiated MTU
        if acquire:
            await acquire()
        print(f"connected to {address}, MTU {client.mtu_size}")
        status = p.Status.unpack(await client.read_gatt_char(p.STATUS_UUID))
        print(f"status: {status}")
        await client.start_notify(p.CONTROL_UUID, lambda _, b: control.put_nowait(bytes(b)))
        await client.start_notify(p.DATA_UUID, lambda _, b: data.put_nowait(bytes(b)))
        await client.start_notify(p.STATUS_UUID, lambda _, b: status_q.put_nowait(bytes(b)))

        async def request(raw: bytes) -> p.Response:
            await client.write_gatt_char(p.CONTROL_UUID, raw, response=True)
            return p.Response.unpack(await asyncio.wait_for(control.get(), 5))

        chunks: list[p.Chunk] = []
        next_seq = status.oldest_seq if status.ready_chunks else status.newest_seq
        while len(chunks) < count:
            t0 = time.monotonic()
            response = await request(p.get_request(next_seq))
            if response.result is p.Result.NOT_FOUND:
                print(f"no chunk >= {next_seq} yet, waiting up to {wait_s:.0f} s for one…")
                try:
                    await asyncio.wait_for(status_q.get(), wait_s)
                except TimeoutError:
                    print("no new chunk: stopping")
                    break
                continue
            if response.result is not p.Result.OK:
                raise p.ProtocolError(f"GET {next_seq}: {response.result.name}")
            seq, n_frames = response.get_params()
            assembler = p.ChunkAssembler(seq, n_frames)
            while not assembler.complete:
                assembler.add(await asyncio.wait_for(data.get(), 10))
            chunk = assembler.chunk()  # checks length and CRC
            dt = time.monotonic() - t0
            size = len(chunk.stream())
            gap = " GAP_BEFORE" if chunk.header.flags & p.ChunkFlags.GAP_BEFORE else ""
            print(
                f"chunk {seq}: {chunk.header.n_samples} samples from {chunk.header.start_uptime_ms} ms, "
                f"{n_frames} frames, {size} bytes in {dt:.2f} s ({size / dt / 1000:.1f} kB/s), CRC ok{gap}"
            )
            if ack:
                result = (await request(p.ack_request(seq))).result
                print(f"  ACK {seq}: {result.name}")
            chunks.append(chunk)
            next_seq = seq + 1
        final = p.Status.unpack(await client.read_gatt_char(p.STATUS_UUID))
        print(f"status: ready {final.ready_chunks}/{final.capacity_chunks}, dropped {final.dropped_chunks}")
        return chunks


def main() -> int:
    parser = argparse.ArgumentParser(description="BLE smoke test of the pin's GATT service.")
    parser.add_argument("--address", help="BLE address (default: the strongest pin found by a scan)")
    parser.add_argument("--count", type=int, default=3, help="chunks to download (default 3)")
    parser.add_argument("--no-ack", action="store_true", help="leave the chunks in the pin's buffer")
    parser.add_argument("--wait", type=float, default=15, help="seconds to wait for a new chunk (default 15)")
    parser.add_argument("-o", "--output", type=Path, help="write the downloaded audio to this WAV (IMA ADPCM)")
    args = parser.parse_args()

    address = args.address
    if not address:
        pins = asyncio.run(scan(5))
        if not pins:
            print("no pin found", file=sys.stderr)
            return 1
        address = pins[0].address
    try:
        chunks = asyncio.run(session(address, args.count, not args.no_ack, args.wait))
    except (p.ProtocolError, TimeoutError) as e:
        print(f"error: {e!r}", file=sys.stderr)
        return 1
    if args.output and chunks:
        write_ima_wav(args.output, [c.payload for c in chunks], sum(c.header.n_samples for c in chunks))
        print(f"{args.output}: {len(chunks)} chunks")
    return 0 if chunks else 1


if __name__ == "__main__":
    sys.exit(main())
