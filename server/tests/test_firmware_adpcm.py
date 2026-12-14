"""The firmware's C encoder must produce exactly the bytes the server's Python codec expects."""

import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from recorder.audio import codecs

FIRMWARE = Path(__file__).resolve().parents[2] / "firmware"
COMPONENT = FIRMWARE / "components" / "adpcm"


@pytest.fixture(scope="module")
def encoder(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if shutil.which("gcc") is None:
        pytest.skip("gcc not available")
    exe = tmp_path_factory.mktemp("adpcm") / "encode_stdin"
    sources = [str(COMPONENT / "ima_adpcm.c"), str(FIRMWARE / "test_host" / "encode_stdin.c")]
    subprocess.run(
        ["gcc", "-O2", "-Wall", "-Werror", f"-I{COMPONENT / 'include'}", *sources, "-o", str(exe)], check=True
    )
    return exe


def test_c_encoder_is_bit_exact(encoder: Path) -> None:
    rng = np.random.default_rng(1)
    t = np.arange(16000 * 3) / 16000
    sweep = 0.5 * np.sin(2 * np.pi * (100 + 1500 * t) * t)
    signal = np.clip(sweep + 0.05 * rng.normal(size=t.size), -1, 1)
    pcm = (signal * 32767).astype("<i2")
    pcm[1000:1100] = 32767  # clipping
    pcm[2000:2100] = -32768
    c_bytes = subprocess.run([str(encoder)], input=pcm.tobytes(), stdout=subprocess.PIPE, check=True).stdout
    assert c_bytes == codecs.encode_ima_adpcm(pcm)

    # quality on a speech-band sweep (100 Hz -> 3.5 kHz)
    speech = (0.5 * np.sin(2 * np.pi * (100 * t + 567 * t**2)) * 32767).astype("<i2")
    c_bytes = subprocess.run([str(encoder)], input=speech.tobytes(), stdout=subprocess.PIPE, check=True).stdout
    decoded = codecs.decode_ima_adpcm(c_bytes)[: len(speech)]
    noise = speech.astype(np.float64) - decoded
    assert 10 * np.log10(np.sum(speech.astype(np.float64) ** 2) / np.sum(noise**2)) > 20
