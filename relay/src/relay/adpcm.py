"""IMA ADPCM encoder, the same algorithm as the firmware (firmware/components/adpcm): identical bytes for the same PCM.

Only used to send audio files: a real pin encodes its own audio. The format is in docs/protocol/ingest.md, "Codecs".
"""

from __future__ import annotations

import struct

BLOCK_BYTES = 256
BLOCK_SAMPLES = 505

# fmt: off
_STEP = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487,
    12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
)
_INDEX = (-1, -1, -1, -1, 2, 4, 6, 8)
# fmt: on


class Encoder:
    """Keeps the step index from one call to the next, as the pin does from one chunk to the next."""

    def __init__(self) -> None:
        self._index = 0

    def encode(self, pcm: bytes) -> bytes:
        """Encode 16-bit little-endian mono PCM. The last block is padded with zeros."""
        samples = [sample for (sample,) in struct.iter_unpack("<h", pcm)]
        samples += [0] * (-len(samples) % BLOCK_SAMPLES)
        return b"".join(
            self._block(samples[start : start + BLOCK_SAMPLES]) for start in range(0, len(samples), BLOCK_SAMPLES)
        )

    def _block(self, samples: list[int]) -> bytes:
        predictor, index = samples[0], self._index
        out = bytearray(struct.pack("<hBB", predictor, index, 0))
        codes = []
        for sample in samples[1:]:
            step = _STEP[index]
            delta = abs(sample - predictor)
            sign = 8 if sample < predictor else 0
            code = 0
            diff = step >> 3
            if delta >= step:
                code = 4
                delta -= step
                diff += step
            if delta >= step >> 1:
                code |= 2
                delta -= step >> 1
                diff += step >> 1
            if delta >= step >> 2:
                code |= 1
                diff += step >> 2
            predictor = max(predictor - diff, -32768) if sign else min(predictor + diff, 32767)
            index = min(max(index + _INDEX[code], 0), 88)
            codes.append(sign | code)
        self._index = index
        out += bytes(low | high << 4 for low, high in zip(codes[::2], codes[1::2], strict=True))
        return bytes(out)
