"""In-memory audio codecs. Nothing here touches the filesystem.

pcm_s16le      raw little-endian 16-bit mono
ima_adpcm_256  WAV-compatible IMA ADPCM (Microsoft "IMA ADPCM" block format), mono, 256-byte blocks:
               4-byte header (int16 first sample, uint8 step index, uint8 0) + 252 bytes = 504 nibbles,
               low nibble first -> 505 samples per block.
"""

from __future__ import annotations

import struct

import numpy as np
import numpy.typing as npt

CODECS = ("pcm_s16le", "ima_adpcm_256")
ADPCM_BLOCK_BYTES = 256
ADPCM_SAMPLES_PER_BLOCK = 505

# fmt: off
STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487,
    12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
)
INDEX_TABLE = (-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8)
# fmt: on


class CodecError(ValueError):
    pass


def n_samples(codec: str, n_bytes: int) -> int:
    """Number of samples in a body, validating its length."""
    if codec == "pcm_s16le":
        if n_bytes % 2:
            raise CodecError("pcm_s16le body must have an even length")
        return n_bytes // 2
    if codec == "ima_adpcm_256":
        if n_bytes % ADPCM_BLOCK_BYTES:
            raise CodecError(f"ima_adpcm_256 body must be a multiple of {ADPCM_BLOCK_BYTES} bytes")
        return n_bytes // ADPCM_BLOCK_BYTES * ADPCM_SAMPLES_PER_BLOCK
    raise CodecError(f"unknown codec {codec!r}")


def _decode_ima_block(block: bytes, out: list[int]) -> None:
    predictor, index, _reserved = struct.unpack_from("<hBB", block, 0)
    if index > 88:
        raise CodecError(f"bad ADPCM step index {index}")
    out.append(predictor)
    for byte in block[4:]:
        for nibble in (byte & 0x0F, byte >> 4):
            step = STEP_TABLE[index]
            diff = step >> 3
            if nibble & 1:
                diff += step >> 2
            if nibble & 2:
                diff += step >> 1
            if nibble & 4:
                diff += step
            if nibble & 8:
                predictor -= diff
            else:
                predictor += diff
            if predictor > 32767:
                predictor = 32767
            elif predictor < -32768:
                predictor = -32768
            index += INDEX_TABLE[nibble]
            if index < 0:
                index = 0
            elif index > 88:
                index = 88
            out.append(predictor)


def decode_ima_adpcm(data: bytes) -> npt.NDArray[np.int16]:
    n_samples("ima_adpcm_256", len(data))
    out: list[int] = []
    for offset in range(0, len(data), ADPCM_BLOCK_BYTES):
        _decode_ima_block(data[offset : offset + ADPCM_BLOCK_BYTES], out)
    return np.asarray(out, dtype=np.int16)


def encode_ima_adpcm(samples: npt.ArrayLike) -> bytes:
    """Reference encoder (tests, and the same algorithm as the firmware). Pads the last block with zeros."""
    pcm = np.asarray(samples, dtype=np.int16)
    pad = (-len(pcm)) % ADPCM_SAMPLES_PER_BLOCK
    if pad:
        pcm = np.concatenate([pcm, np.zeros(pad, dtype=np.int16)])
    out = bytearray()
    index = 0
    for start in range(0, len(pcm), ADPCM_SAMPLES_PER_BLOCK):
        block: list[int] = pcm[start : start + ADPCM_SAMPLES_PER_BLOCK].tolist()
        predictor = block[0]
        out += struct.pack("<hBB", predictor, index, 0)
        nibbles: list[int] = []
        for sample in block[1:]:
            step = STEP_TABLE[index]
            delta = sample - predictor
            nibble = 0
            if delta < 0:
                nibble = 8
                delta = -delta
            diff = step >> 3
            if delta >= step:
                nibble |= 4
                delta -= step
                diff += step
            if delta >= step >> 1:
                nibble |= 2
                delta -= step >> 1
                diff += step >> 1
            if delta >= step >> 2:
                nibble |= 1
                diff += step >> 2
            predictor = predictor - diff if nibble & 8 else predictor + diff
            predictor = max(-32768, min(32767, predictor))
            index = max(0, min(88, index + INDEX_TABLE[nibble]))
            nibbles.append(nibble)
        for i in range(0, len(nibbles), 2):
            out.append(nibbles[i] | (nibbles[i + 1] << 4))
    return bytes(out)


def decode_to_float(codec: str, data: bytes) -> npt.NDArray[np.float32]:
    """Decode a chunk body to float32 in [-1, 1] (what faster-whisper expects)."""
    if codec == "pcm_s16le":
        n_samples(codec, len(data))
        pcm: npt.NDArray[np.int16] = np.frombuffer(data, dtype="<i2")
    elif codec == "ima_adpcm_256":
        pcm = decode_ima_adpcm(data)
    else:
        raise CodecError(f"unknown codec {codec!r}")
    return pcm.astype(np.float32) / 32768.0
