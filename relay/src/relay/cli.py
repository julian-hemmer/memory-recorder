"""The `relay` command."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import secrets
import signal
import sys
import time
from datetime import datetime
from pathlib import Path

from . import __version__
from .protocol import Codec

CODECS = {codec.ingest_name: codec for codec in Codec}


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


def _run(args: argparse.Namespace) -> int:
    import httpx

    from . import config
    from .forward import Unauthorized
    from .link import BleakPinLink
    from .run import Relay
    from .session import UnsupportedProtocol
    from .state import AlreadyRunning, StateFile, runtime_dir

    logging.getLogger("relay").setLevel(logging.INFO)  # one line per chunk, without httpx's own

    async def main(settings: config.Config) -> None:
        task = asyncio.current_task()
        assert task is not None
        for signum in (signal.SIGINT, signal.SIGTERM):  # both disconnect from the pin before leaving
            asyncio.get_running_loop().add_signal_handler(signum, task.cancel)
        async with httpx.AsyncClient(timeout=30) as client:
            await Relay(settings, client, BleakPinLink.connect, report=state.write).run()

    state = StateFile(runtime_dir())
    try:
        settings = config.load(args.config or config.default_path())
        with state.owned():
            asyncio.run(main(settings))
    except asyncio.CancelledError:
        print("stopped", file=sys.stderr)
    except (config.ConfigError, AlreadyRunning, Unauthorized, UnsupportedProtocol) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def _status(args: argparse.Namespace) -> int:
    from .state import StateFile, describe, runtime_dir

    file = StateFile(runtime_dir())
    running = file.running()
    state = file.read()
    if state is None:
        print("relay    running, no state yet" if running else "relay    not running")
    else:
        print(describe(state, running=running))
    return 0 if running else 1


def _send(args: argparse.Namespace) -> int:
    import httpx

    from .forward import Forwarder, Unauthorized
    from .protocol import Chunk
    from .send import SendError, duration_ms, send_file

    token = os.environ.get("RELAY_TOKEN")
    if not token:
        print("error: set RELAY_TOKEN to this relay's token (RELAY_TOKENS in the server's .env)", file=sys.stderr)
        return 1
    if args.boot_id is not None and args.start is None:
        print("error: --boot-id continues an earlier run: give its --start too", file=sys.stderr)
        return 1
    if not args.file.is_file():
        print(f"error: {args.file} is not a file", file=sys.stderr)
        return 1
    boot_id: int = secrets.randbits(32) if args.boot_id is None else args.boot_id

    def show(chunk: Chunk, start_ms: int) -> None:
        header = chunk.header
        when = datetime.fromtimestamp(start_ms / 1000)
        print(f"seq {header.seq}  {when:%Y-%m-%d %H:%M:%S}  {header.n_samples / header.sample_rate:.1f} s")

    async def main() -> int:
        start_ms = args.start
        if start_ms is None:
            start_ms = time.time_ns() // 1_000_000 - await duration_ms(args.file)
        start = datetime.fromtimestamp(start_ms / 1000).astimezone().isoformat(timespec="milliseconds")
        print(
            f"sending as {args.device}; to continue this run: --start {start} --boot-id {boot_id:08x}", file=sys.stderr
        )
        async with httpx.AsyncClient(timeout=30) as client:
            return await send_file(
                Forwarder(client, args.server, relay_id=args.relay_id, token=token),
                args.file,
                device_id=args.device,
                boot_id=boot_id,
                start_epoch_ms=start_ms,
                codec=CODECS[args.codec],
                on_sent=show,
            )

    try:
        sent = asyncio.run(main())
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except (SendError, Unauthorized) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{sent} chunk(s) sent", file=sys.stderr)
    return 0


def _epoch_ms(text: str) -> int:
    try:
        return round(datetime.fromisoformat(text).timestamp() * 1000)  # local time when there is no UTC offset
    except (ValueError, OverflowError) as exc:
        raise argparse.ArgumentTypeError(f"not an ISO 8601 date and time: {text!r}") from exc


def _server_url(text: str) -> str:
    from .config import check_server_url

    try:
        check_server_url(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return text


def _boot_id(text: str) -> int:
    if not re.fullmatch(r"[0-9a-f]{8}", text):
        raise argparse.ArgumentTypeError(f"not 8 lower-case hex digits: {text!r}")
    return int(text, 16)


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
    run = sub.add_parser(
        "run",
        help="forward the pin's audio to the server, until stopped",
        description="Download chunks from the pin, forward them to the server and ACK them. Connects again whenever "
        "the pin comes back in range. Stops on Ctrl+C or SIGTERM, or if the server refuses this relay.",
    )
    run.add_argument(
        "--config",
        type=Path,
        metavar="FILE",
        help="default ~/.config/memory-recorder/relay.toml; the token is read from the .token file next to it",
    )
    run.set_defaults(func=_run)
    status = sub.add_parser(
        "status",
        help="show what `relay run` is doing",
        description="Show the pin's last Status and whether its audio reaches the server. Exits with 1 if "
        "`relay run` is not running.",
    )
    status.set_defaults(func=_status)
    send = sub.add_parser(
        "send",
        help="send an audio file to the server as a pin would",
        description="Send an audio file (any format ffmpeg reads) to the server in 10 s chunks, as if a pin had "
        "recorded it. The relay's token is read from the RELAY_TOKEN environment variable.",
    )
    send.add_argument("file", type=Path, help="the audio file")
    send.add_argument(
        "--start",
        type=_epoch_ms,
        metavar="TIME",
        help="when the first sample was recorded, e.g. 2026-12-15T09:30 (local time unless it has a UTC offset; "
        "default: as if the recording ended now)",
    )
    send.add_argument("--codec", choices=CODECS, default=Codec.IMA_ADPCM_256.ingest_name, help="default %(default)s")
    send.add_argument(
        "--server", type=_server_url, default="http://127.0.0.1:8000", metavar="URL", help="default %(default)s"
    )
    send.add_argument("--relay-id", default="relay-laptop", metavar="ID", help="default %(default)s")
    send.add_argument("--device", default="pin-file", metavar="ID", help="the pin to act as (default %(default)s)")
    send.add_argument(
        "--boot-id",
        type=_boot_id,
        metavar="HEX",
        help="reuse the boot id of an earlier run, with the same file and --start, to continue it: the server ignores "
        "the chunks it already has (default: random, a new recording)",
    )
    send.set_defaults(func=_send)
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
