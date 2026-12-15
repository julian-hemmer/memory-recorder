# /// script
# requires-python = ">=3.12"
# dependencies = ["pyserial>=3.5"]
# ///
"""Download the pin's most recent audio over USB and write it to a WAV file.

    uv run firmware/tools/serial_dump.py -s 30 -o pin.wav

The pin keeps the last minute of microphone audio in PSRAM. This sends its console the `dump <seconds>` command,
reads the MRDUMP lines (format in firmware/components/dumpfmt/include/mr_dumpfmt.h), asks again for frames that
arrived damaged, then sends `resume`. The port is opened without touching RTS, so the board is not reset.
Close `idf.py monitor` first: only one program may use the port.

`--from-file LOG` decodes MRDUMP lines saved from any terminal instead (no pyserial needed).
"""

from __future__ import annotations

import argparse
import base64
import binascii
import math
import sys
import time
import wave
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

PREFIX = "MRDUMP "


class DumpError(Exception):
    pass


@dataclass
class Dump:
    rate: int = 0
    samples: int = 0
    n_frames: int = 0
    frame_samples: int = 0
    total_crc: int | None = None
    frames: dict[int, bytes] = field(default_factory=dict)
    bad: set[int] = field(default_factory=set)

    @property
    def missing(self) -> list[int]:
        return [i for i in range(self.n_frames) if i not in self.frames]

    def feed(self, line: str) -> str | None:
        """Parse one line. Returns BEGIN, F or END for MRDUMP lines, None for anything else (logs, garbled lines)."""
        line = line.strip()
        if not line.startswith(PREFIX):
            return None
        kind, *rest = line[len(PREFIX) :].split(" ")
        try:
            return self._parse(kind, rest)
        except (ValueError, IndexError):
            return None  # truncated or garbled: a damaged frame is then missing and asked again

    def _parse(self, kind: str, rest: list[str]) -> str | None:
        if kind == "ERR":
            raise DumpError("pin: " + " ".join(rest))
        if kind == "BEGIN":
            version, rate, samples, n_frames, frame_samples = (int(x) for x in rest)
            if version != 1:
                raise DumpError(f"unsupported dump version {version}")
            self.rate, self.samples, self.n_frames, self.frame_samples = rate, samples, n_frames, frame_samples
            self.frames.clear()
            self.bad.clear()
            self.total_crc = None
        elif kind == "F":
            index, crc, payload = int(rest[0]), int(rest[1], 16), rest[2] if len(rest) > 2 else ""
            try:
                data = base64.b64decode(payload, validate=True)
            except binascii.Error:
                data = None
            if data is None or binascii.crc32(data) != crc or not 0 <= index < self.n_frames:
                self.bad.add(index)
            else:
                self.frames[index] = data
                self.bad.discard(index)
        elif kind == "END":
            self.total_crc = int(rest[1], 16)
        else:
            return None
        return kind

    def pcm(self) -> bytes:
        if self.missing:
            raise DumpError(f"{len(self.missing)} frame(s) missing, first {self.missing[0]}")
        data = b"".join(self.frames[i] for i in range(self.n_frames))
        if len(data) != 2 * self.samples:
            raise DumpError(f"got {len(data) // 2} samples, expected {self.samples}")
        if self.total_crc is not None and binascii.crc32(data) != self.total_crc:
            raise DumpError("whole-dump CRC mismatch")
        return data


def decode_lines(lines: Iterable[str]) -> Dump:
    dump = Dump()
    for line in lines:
        dump.feed(line)
    if dump.n_frames == 0:
        raise DumpError("no MRDUMP BEGIN line found")
    return dump


def write_wav(path: Path, pcm: bytes, rate: int) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def levels(pcm: bytes) -> tuple[float, float]:
    """RMS and peak in dBFS."""
    import array

    a = array.array("h")
    a.frombytes(pcm)
    if sys.byteorder == "big":
        a.byteswap()
    if not a:
        return -120.0, -120.0
    rms = math.sqrt(sum(x * x for x in a) / len(a)) / 32768
    peak = max(abs(x) for x in a) / 32768
    return tuple(20 * math.log10(v) if v > 0 else -120.0 for v in (rms, peak))  # type: ignore[return-value]


def read_until(readline: Callable[[], str], dump: Dump, kind: str, timeout_s: float) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        line = readline()
        if line and dump.feed(line) == kind:
            return
    raise DumpError(f"timed out waiting for MRDUMP {kind}")


def dump_from_serial(port: str, seconds: int, retries: int) -> Dump:
    import serial  # imported here so --from-file works without pyserial

    ser = serial.Serial()
    ser.port = port
    ser.baudrate = 115200  # ignored by USB-Serial-JTAG
    ser.timeout = 0.5
    ser.rts = False  # RTS high with DTR low resets the ESP32-S3: never raise it
    ser.dtr = True
    ser.open()

    def send(cmd: str) -> None:
        ser.write(cmd.encode() + b"\n")
        ser.flush()

    pending = bytearray()

    def readline() -> str:
        """A complete line, or "" if none arrived before the timeout (partial data is kept for the next call)."""
        pending.extend(ser.read_until(b"\n"))
        if not pending.endswith(b"\n"):
            return ""
        line = pending.decode("ascii", errors="replace")
        pending.clear()
        return line

    try:
        ser.reset_input_buffer()
        send("")
        send(f"dump {seconds}")
        dump = Dump()
        read_until(readline, dump, "BEGIN", 5)
        print(f"receiving {dump.samples / dump.rate:.1f} s in {dump.n_frames} frames…", file=sys.stderr)
        read_until(readline, dump, "END", 30 + dump.n_frames * 0.05)
        for attempt in range(retries):
            todo = dump.missing
            if not todo:
                break
            print(f"asking again for {len(todo)} damaged frame(s) (try {attempt + 1})", file=sys.stderr)
            for i in todo:
                dump.bad.discard(i)
                send(f"frame {i}")
                deadline = time.monotonic() + 2
                while i not in dump.frames and i not in dump.bad and time.monotonic() < deadline:
                    dump.feed(readline())
        return dump
    finally:
        send("resume")
        ser.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download the pin's recent audio over USB into a WAV file.")
    parser.add_argument("-p", "--port", default="/dev/ttyACM0")
    parser.add_argument("-s", "--seconds", type=int, default=30, help="most recent seconds to fetch (default 30)")
    parser.add_argument("-o", "--output", type=Path, default=Path("pin.wav"))
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--from-file", type=Path, help="decode MRDUMP lines saved in this file instead")
    args = parser.parse_args(argv)
    try:
        if args.from_file:
            dump = decode_lines(args.from_file.read_text(errors="replace").splitlines())
        else:
            dump = dump_from_serial(args.port, args.seconds, args.retries)
        pcm = dump.pcm()
    except DumpError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except OSError as e:  # includes serial.SerialException
        print(f"error: {e}\n(is idf.py monitor or another program using the port?)", file=sys.stderr)
        return 1
    write_wav(args.output, pcm, dump.rate)
    rms, peak = levels(pcm)
    print(f"{args.output}: {dump.samples / dump.rate:.1f} s, RMS {rms:.1f} dBFS, peak {peak:.1f} dBFS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
