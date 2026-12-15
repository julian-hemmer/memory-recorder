"""The `relay` command."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from . import __version__


def _scan(args: argparse.Namespace) -> int:
    from .ble import scan  # imported here so `relay --help` works without a Bluetooth stack

    pins = asyncio.run(scan(args.timeout))
    if not pins:
        print("no pin found", file=sys.stderr)
        return 1
    for pin in pins:
        print(f"{pin.address}  {pin.device_id}  {pin.name or '?':<12} {pin.rssi} dBm")
    return 0


def _dump(args: argparse.Namespace) -> int:
    from .link import BleakPinLink
    from .session import DownloadedChunk, PinSession, SessionError

    out: Path = args.dir
    out.mkdir(parents=True, exist_ok=True)
    stop = asyncio.Event()
    saved = 0

    async def save(item: DownloadedChunk) -> None:
        nonlocal saved
        header = item.chunk.header
        path = out / f"{item.device_id}-{header.boot_id:08x}-{header.seq:06d}.chunk"
        with path.open("wb") as f:
            f.write(item.chunk.stream())
            f.flush()
            os.fsync(f.fileno())  # on disk before the pin frees it
        saved += 1
        seconds = header.n_samples / header.sample_rate
        print(f"{path.name}  {seconds:.1f} s  {header.codec.ingest_name}  {item.start_epoch_ms}")
        if args.count and saved >= args.count:
            stop.set()

    async def main() -> None:
        link = await BleakPinLink.connect(args.address)
        await PinSession(link).run(save, stop=stop)

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except SessionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{saved} chunk(s) saved in {out}", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="relay", description="BLE relay for the memory-recorder pin.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="log the session")
    sub = parser.add_subparsers(dest="command", required=True)
    scan = sub.add_parser("scan", help="list nearby pins")
    scan.add_argument("--timeout", type=float, default=5.0, help="seconds to scan (default 5)")
    scan.set_defaults(func=_scan)
    dump = sub.add_parser(
        "dump",
        help="download chunks from a pin into files, ACK each one once written",
        description="Download chunks from a bonded pin into DIR (header + payload, as in docs/protocol/ble.md) "
        "and ACK each one once it is on disk. Stops after --count chunks, or on Ctrl+C.",
    )
    dump.add_argument("address", help="the pin's BLE address, from `relay scan`")
    dump.add_argument("dir", type=Path, help="directory for the .chunk files")
    dump.add_argument("--count", type=int, default=0, help="stop after this many chunks (default: never)")
    dump.set_defaults(func=_dump)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING, format="%(asctime)s %(levelname)s %(message)s"
    )
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    sys.exit(main())
