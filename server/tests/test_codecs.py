import io
import struct

import numpy as np
import pytest

from recorder.audio import codecs


def tone(seconds=1.0, sr=16000):
    t = np.arange(int(seconds * sr)) / sr
    sig = 0.4 * np.sin(2 * np.pi * 440 * t) + 0.2 * np.sin(2 * np.pi * 1234 * t)
    return (sig * 32767).astype(np.int16)


def snr_db(ref, test):
    ref = ref.astype(np.float64)
    noise = ref - test.astype(np.float64)
    return 10 * np.log10(np.sum(ref**2) / max(np.sum(noise**2), 1e-9))


def test_n_samples_validation():
    assert codecs.n_samples("pcm_s16le", 320) == 160
    assert codecs.n_samples("ima_adpcm_256", 512) == 1010
    with pytest.raises(codecs.CodecError):
        codecs.n_samples("pcm_s16le", 3)
    with pytest.raises(codecs.CodecError):
        codecs.n_samples("ima_adpcm_256", 300)


def test_adpcm_roundtrip_quality():
    pcm = tone(2.0)
    data = codecs.encode_ima_adpcm(pcm)
    assert len(data) % 256 == 0
    decoded = codecs.decode_ima_adpcm(data)[: len(pcm)]
    assert snr_db(pcm, decoded) > 20


def test_adpcm_matches_libsndfile():
    """Our decoder must agree with libsndfile on a WAV IMA ADPCM file with 256-byte blocks."""
    sf = pytest.importorskip("soundfile")
    pcm = tone(1.0)
    ours = codecs.encode_ima_adpcm(pcm)
    n_blocks = len(ours) // 256
    fmt = struct.pack("<HHIIHHHH", 0x11, 1, 16000, 16000 * 256 // 505, 256, 4, 2, 505)
    fact = struct.pack("<I", n_blocks * 505)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"fact" + struct.pack("<I", 4) + fact
    body += b"data" + struct.pack("<I", len(ours)) + ours
    wav = b"RIFF" + struct.pack("<I", len(body)) + body
    theirs, sr = sf.read(io.BytesIO(wav), dtype="int16")
    assert sr == 16000
    np.testing.assert_array_equal(codecs.decode_ima_adpcm(ours)[: len(theirs)], theirs)


def test_decode_to_float_range():
    pcm = np.array([0, 16384, -32768], dtype="<i2").tobytes()
    out = codecs.decode_to_float("pcm_s16le", pcm)
    assert out.dtype == np.float32 and out.tolist() == [0.0, 0.5, -1.0]
