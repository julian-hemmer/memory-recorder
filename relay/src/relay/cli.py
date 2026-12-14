"""The `relay` command."""

from __future__ import annotations

import argparse
import asyncio
import sys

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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="relay", description="BLE relay for the memory-recorder pin.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    scan = sub.add_parser("scan", help="list nearby pins")
    scan.add_argument("--timeout", type=float, default=5.0, help="seconds to scan (default 5)")
    scan.set_defaults(func=_scan)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    sys.exit(main())
