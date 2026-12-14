"""Round trip: PCM -> C framing (build/dump_stdin) -> firmware/tools/serial_dump.py decoder -> same PCM.

Standard library only (run by `make test` in CI): python3 test_dump_roundtrip.py build/dump_stdin
"""

import contextlib
import importlib.util
import random
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("serial_dump", HERE.parent / "tools" / "serial_dump.py")
assert spec
assert spec.loader
serial_dump = importlib.util.module_from_spec(spec)
sys.modules["serial_dump"] = serial_dump  # dataclasses look the module up while building the class
spec.loader.exec_module(serial_dump)


def frame_lines(dump_stdin: str, pcm: bytes) -> list[str]:
    out = subprocess.run([dump_stdin], input=pcm, stdout=subprocess.PIPE, check=True).stdout
    return out.decode().splitlines()


def expect_error(fn, text: str = "") -> None:
    try:
        fn()
    except serial_dump.DumpError as e:
        if text not in str(e):
            raise AssertionError(f"error {e!r} does not mention {text!r}") from e
        return
    raise AssertionError("DumpError not raised")


def main() -> int:
    dump_stdin = sys.argv[1]
    rng = random.Random(1)
    for n in (0, 1, 511, 512, 513, 16000 * 3 + 7):
        pcm = b"".join(rng.randint(-32768, 32767).to_bytes(2, "little", signed=True) for _ in range(n))
        lines = frame_lines(dump_stdin, pcm)
        if n == 0:
            with contextlib.suppress(serial_dump.DumpError):  # BEGIN with 0 frames: no data, must not crash
                serial_dump.decode_lines(lines).pcm()
            continue
        dump = serial_dump.decode_lines(lines)
        assert dump.rate == 16000
        assert dump.samples == n, (dump.samples, n)
        assert dump.pcm() == pcm, f"round trip differs for {n} samples"

    # a damaged frame is detected, then repaired by a re-sent copy (what `frame <i>` does)
    pcm = bytes(range(256)) * 8  # 1024 samples, 2 frames
    lines = frame_lines(dump_stdin, pcm)
    good = next(line for line in lines if line.startswith("MRDUMP F 1 "))
    broken = [line[:-4] + ("AAAA" if not line.endswith("AAAA") else "BBBB") if line == good else line for line in lines]
    dump = serial_dump.decode_lines(broken)
    assert dump.missing == [1], dump.missing
    assert dump.bad == {1}, dump.bad
    dump.feed(good)
    assert dump.pcm() == pcm

    # a lost frame is reported
    expect_error(serial_dump.decode_lines([line for line in lines if line != good]).pcm, "missing")

    # an ERR line from the pin is raised
    expect_error(lambda: serial_dump.decode_lines(["MRDUMP ERR no audio yet"]), "no audio yet")

    print("ok: dump round trip")
    return 0


if __name__ == "__main__":
    sys.exit(main())
