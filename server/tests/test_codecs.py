import numpy as np
import pytest

from recorder.audio import codecs


def test_adpcm_round_trip_quality() -> None:
    t = np.arange(16_000) / 16_000
    pcm = (0.4 * np.sin(2 * np.pi * 440 * t) * 32767).astype(np.int16)
    decoded = codecs.decode_ima_adpcm(codecs.encode_ima_adpcm(pcm))[: len(pcm)]
    noise = pcm.astype(np.float64) - decoded
    snr = 10 * np.log10(np.sum(pcm.astype(np.float64) ** 2) / np.sum(noise**2))
    assert snr > 20


def test_n_samples() -> None:
    assert codecs.n_samples("pcm_s16le", 320) == 160
    assert codecs.n_samples("ima_adpcm_256", 512) == 1010
    with pytest.raises(codecs.CodecError):
        codecs.n_samples("ima_adpcm_256", 300)
    with pytest.raises(codecs.CodecError):
        codecs.n_samples("pcm_s16le", 3)
    with pytest.raises(codecs.CodecError):
        codecs.n_samples("opus", 10)


def test_decode_to_float_range() -> None:
    pcm = np.array([-32768, 0, 32767], dtype="<i2")
    out = codecs.decode_to_float("pcm_s16le", pcm.tobytes())
    assert out.dtype == np.float32
    assert out.min() == -1.0
    assert out.max() < 1.0


def test_bad_step_index() -> None:
    block = bytearray(256)
    block[2] = 89
    with pytest.raises(codecs.CodecError):
        codecs.decode_ima_adpcm(bytes(block))
