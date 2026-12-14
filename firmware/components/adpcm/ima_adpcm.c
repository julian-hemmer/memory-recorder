#include "ima_adpcm.h"

static const int16_t STEP[89] = {
    7,    8,     9,     10,    11,    12,    13,    14,    16,    17,    19,    21,    23,    25,    28,
    31,   34,    37,    41,    45,    50,    55,    60,    66,    73,    80,    88,    97,    107,   118,
    130,  143,   157,   173,   190,   209,   230,   253,   279,   307,   337,   371,   408,   449,   494,
    544,  598,   658,   724,   796,   876,   963,   1060,  1166,  1282,  1411,  1552,  1707,  1878,  2066,
    2272, 2499,  2749,  3024,  3327,  3660,  4026,  4428,  4871,  5358,  5894,  6484,  7132,  7845,  8630,
    9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
};
static const int8_t INDEX[16] = {-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8};

void ima_adpcm_init(ima_adpcm_state_t *st) {
    st->index = 0;
}

static inline int clamp(int v, int lo, int hi) {
    return v < lo ? lo : (v > hi ? hi : v);
}

void ima_adpcm_encode_block(ima_adpcm_state_t *st, const int16_t *pcm, uint8_t *out) {
    int predictor = pcm[0];
    int index = st->index;
    out[0] = (uint8_t)(predictor & 0xff);
    out[1] = (uint8_t)((predictor >> 8) & 0xff);
    out[2] = (uint8_t)index;
    out[3] = 0;
    uint8_t *p = out + 4;
    for (int i = 1; i < IMA_ADPCM_BLOCK_SAMPLES; i++) {
        int step = STEP[index];
        int delta = pcm[i] - predictor;
        int nibble = 0;
        if (delta < 0) {
            nibble = 8;
            delta = -delta;
        }
        int diff = step >> 3;
        if (delta >= step) {
            nibble |= 4;
            delta -= step;
            diff += step;
        }
        if (delta >= (step >> 1)) {
            nibble |= 2;
            delta -= step >> 1;
            diff += step >> 1;
        }
        if (delta >= (step >> 2)) {
            nibble |= 1;
            diff += step >> 2;
        }
        predictor = clamp((nibble & 8) ? predictor - diff : predictor + diff, -32768, 32767);
        index = clamp(index + INDEX[nibble], 0, 88);
        if (i & 1) {
            *p = (uint8_t)nibble;  // odd sample -> low nibble
        } else {
            *p++ |= (uint8_t)(nibble << 4);  // even sample -> high nibble
        }
    }
    st->index = index;
}
