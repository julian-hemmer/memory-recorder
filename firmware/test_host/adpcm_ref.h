// Independent IMA ADPCM block decoder (reference for the host tests), written from the format description.
#pragma once
#include <stdint.h>

static const int STEP[89] = {
    7,    8,     9,     10,    11,    12,    13,    14,    16,    17,    19,    21,    23,    25,    28,
    31,   34,    37,    41,    45,    50,    55,    60,    66,    73,    80,    88,    97,    107,   118,
    130,  143,   157,   173,   190,   209,   230,   253,   279,   307,   337,   371,   408,   449,   494,
    544,  598,   658,   724,   796,   876,   963,   1060,  1166,  1282,  1411,  1552,  1707,  1878,  2066,
    2272, 2499,  2749,  3024,  3327,  3660,  4026,  4428,  4871,  5358,  5894,  6484,  7132,  7845,  8630,
    9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
};
static const int INDEX[16] = {-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8};

static void decode_block(const uint8_t *in, int16_t *out) {
    int pred = (int16_t)(in[0] | (in[1] << 8));
    int index = in[2];
    out[0] = (int16_t)pred;
    for (int i = 0; i < 504; i++) {
        int nib = (in[4 + i / 2] >> ((i & 1) ? 4 : 0)) & 0xf;
        int step = STEP[index];
        int diff = step >> 3;
        if (nib & 1)
            diff += step >> 2;
        if (nib & 2)
            diff += step >> 1;
        if (nib & 4)
            diff += step;
        pred += (nib & 8) ? -diff : diff;
        pred = pred < -32768 ? -32768 : (pred > 32767 ? 32767 : pred);
        index += INDEX[nib];
        index = index < 0 ? 0 : (index > 88 ? 88 : index);
        out[i + 1] = (int16_t)pred;
    }
}
