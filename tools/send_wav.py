# /// script
# requires-python = ">=3.10"
# dependencies = ["httpx>=0.27"]
# ///
"""Send an audio file to the server exactly like the pin will: 60 s chunks on POST /ingest (docs/protocol.md).

Any format ffmpeg reads (phone .m4a, .wav, .mp3...) is converted in memory to 16 kHz mono 16-bit.

  uv run tools/send_wav.py meeting.m4a --scenario work --start 2026-12-08T10:00
  uv run tools/send_wav.py bar.m4a --scenario personal --replace      # re-ingest, carry labels over

Environment: RECORDER_URL (default https://localhost:8443), RECORDER_TOKEN (token of device pc-wav).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import struct
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

SAMPLE_RATE = 16000
ADPCM_SAMPLES = 505
STEP = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107,
    118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963,
    1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894,
    6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794,
    32767,
)
INDEX = (-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8)


def decode_with_ffmpeg(path: Path) -> bytes:
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-f", "s16le", "-ac", "1", "-ar", str(SAMPLE_RATE), "-"],
        stdout=subprocess.PIPE,
        check=True,
    )
    return proc.stdout


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def encode_ima_adpcm(pcm: bytes) -> bytes:
    """WAV-compatible IMA ADPCM, 256-byte blocks (same algorithm as the firmware and the server decoder)."""
    samples = list(struct.unpack(f"<{len(pcm) // 2}h", pcm[: len(pcm) // 2 * 2]))
    samples += [0] * ((-len(samples)) % ADPCM_SAMPLES)
    out, index = bytearray(), 0
    for start in range(0, len(samples), ADPCM_SAMPLES):
        block = samples[start : start + ADPCM_SAMPLES]
        pred = block[0]
        out += struct.pack("<hBB", pred, index, 0)
        nibbles = []
        for s in block[1:]:
            step, delta, nib = STEP[index], s - pred, 0
            if delta < 0:
                nib, delta = 8, -delta
            diff = step >> 3
            if delta >= step:
                nib |= 4; delta -= step; diff += step  # noqa: E702
            if delta >= step >> 1:
                nib |= 2; delta -= step >> 1; diff += step >> 1  # noqa: E702
            if delta >= step >> 2:
                nib |= 1; diff += step >> 2  # noqa: E702
            pred = max(-32768, min(32767, pred - diff if nib & 8 else pred + diff))
            index = max(0, min(88, index + INDEX[nib]))
            nibbles.append(nib)
        out += bytes(nibbles[i] | (nibbles[i + 1] << 4) for i in range(0, len(nibbles), 2))
    return bytes(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", type=Path)
    ap.add_argument("--start", help="local start time of the recording, e.g. 2026-12-08T10:00 (default: file mtime "
                                    "minus its duration)")
    ap.add_argument("--tz", default="Europe/Paris")
    ap.add_argument("--scenario", choices=["work", "personal", "mixed"])
    ap.add_argument("--label", help="name shown in the web app (default: file name)")
    ap.add_argument("--replace", action="store_true", help="replace the earlier upload of this file, keeping labels")
    ap.add_argument("--server", default=os.environ.get("RECORDER_URL", "https://localhost:8443"))
    ap.add_argument("--token", default=os.environ.get("RECORDER_TOKEN"))
    ap.add_argument("--device", default="pc-wav")
    ap.add_argument("--chunk-s", type=float, default=60)
    ap.add_argument("--codec", choices=["pcm_s16le", "ima_adpcm_256"], default="pcm_s16le")
    ap.add_argument("--realtime", action="store_true", help="wait chunk-s between uploads, like the device")
    ap.add_argument("--cacert", help="CA certificate of the server (make caddy-ca)")
    ap.add_argument("--insecure", action="store_true", help="do not verify TLS (local tests only)")
    args = ap.parse_args()
    if not args.token:
        sys.exit("set RECORDER_TOKEN (the pc-wav token from DEVICE_TOKENS in .env) or pass --token")

    pcm = decode_with_ffmpeg(args.file)
    n_samples = len(pcm) // 2
    duration_s = n_samples / SAMPLE_RATE
    zone = ZoneInfo(args.tz)
    if args.start:
        start = datetime.fromisoformat(args.start)
        start = start if start.tzinfo else start.replace(tzinfo=zone)
    else:
        start = datetime.fromtimestamp(args.file.stat().st_mtime - duration_s, zone)
    start_ms = int(start.timestamp() * 1000)
    boot_id = secrets.token_hex(4)
    digest = sha256_file(args.file)

    if args.codec == "ima_adpcm_256":  # chunks hold whole ADPCM blocks
        chunk_samples = max(1, round(args.chunk_s * SAMPLE_RATE / ADPCM_SAMPLES)) * ADPCM_SAMPLES
    else:
        chunk_samples = int(args.chunk_s * SAMPLE_RATE)
    n_chunks = max(1, -(-n_samples // chunk_samples))
    print(f"{args.file.name}: {duration_s / 60:.1f} min from {start:%Y-%m-%d %H:%M} ({args.tz}), "
          f"{n_chunks} chunks of {chunk_samples / SAMPLE_RATE:.1f}s, boot {boot_id}, codec {args.codec}")

    verify: bool | str = args.cacert or not args.insecure
    with httpx.Client(base_url=args.server, verify=verify, timeout=60) as client:
        for seq in range(n_chunks):
            piece = pcm[seq * chunk_samples * 2 : (seq + 1) * chunk_samples * 2]
            body = encode_ima_adpcm(piece) if args.codec == "ima_adpcm_256" else piece
            headers = {
                "Authorization": f"Bearer {args.token}",
                "X-Device-Id": args.device,
                "X-Boot-Id": boot_id,
                "X-Seq": str(seq),
                "X-Start-Ms": str(start_ms + round(seq * chunk_samples * 1000 / SAMPLE_RATE)),
                "X-Codec": args.codec,
                "X-Sample-Rate": str(SAMPLE_RATE),
                "X-Recording-Label": args.label or args.file.name,
                "X-Source-Sha256": digest,
                "Content-Type": "application/octet-stream",
            }
            if args.scenario:
                headers["X-Scenario"] = args.scenario
            if args.replace:
                headers["X-Replace"] = "1"
            if seq == n_chunks - 1:
                headers["X-Final"] = "1"
            attempt = 0
            while True:
                try:
                    resp = client.post("/ingest", content=body, headers=headers)
                except httpx.TransportError as exc:
                    attempt += 1
                    if attempt == 4:
                        raise
                    print(f"  chunk {seq}: {exc}, retrying")
                    time.sleep(2 * attempt)
                    continue
                if resp.status_code != 503:
                    break
                wait = int(resp.headers.get("Retry-After", "30"))
                print(f"  chunk {seq}: server busy transcribing, waiting {wait}s")
                time.sleep(wait)
            if resp.status_code != 200:
                sys.exit(f"  chunk {seq}: HTTP {resp.status_code} {resp.text}")
            data = resp.json()
            print(f"  chunk {seq + 1}/{n_chunks} ({len(body) / 1e6:.2f} MB) -> {data}")
            if data.get("mute"):
                sys.exit("device is muted in the web app: the server discards the audio. Unmute it in Réglages.")
            if args.realtime and seq < n_chunks - 1:
                time.sleep(args.chunk_s)
    print("done: follow processing on the Enregistrements page")


if __name__ == "__main__":
    main()
