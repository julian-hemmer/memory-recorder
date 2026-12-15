// Host unit test of the ADPCM encoder: decode with an independent reference decoder and check the quality.
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

#include "adpcm_ref.h"
#include "ima_adpcm.h"

static int failures = 0;
#define CHECK(cond, ...)                  \
    do {                                  \
        if (!(cond)) {                    \
            printf("FAIL: " __VA_ARGS__); \
            printf("\n");                 \
            failures++;                   \
        }                                 \
    } while (0)

static double snr_db(const int16_t *ref, const int16_t *got, int n) {
    double s = 0, e = 0;
    for (int i = 0; i < n; i++) {
        s += (double)ref[i] * ref[i];
        e += ((double)ref[i] - got[i]) * ((double)ref[i] - got[i]);
    }
    return 10 * log10(s / (e > 0 ? e : 1e-9));
}

int main(void) {
    enum { BLOCKS = 64, N = BLOCKS * IMA_ADPCM_BLOCK_SAMPLES };
    static int16_t pcm[N], decoded[N];
    static uint8_t enc[BLOCKS * IMA_ADPCM_BLOCK_BYTES];

    // speech-band chirp, 100 Hz -> 3.5 kHz at 16 kHz
    for (int i = 0; i < N; i++) {
        double t = i / 16000.0;
        pcm[i] = (int16_t)(16000 * sin(2 * M_PI * (100 * t + 1700 * t * t / ((double)N / 16000))));
    }
    ima_adpcm_state_t st;
    ima_adpcm_init(&st);
    for (int b = 0; b < BLOCKS; b++) {
        ima_adpcm_encode_block(&st, pcm + b * IMA_ADPCM_BLOCK_SAMPLES, enc + b * IMA_ADPCM_BLOCK_BYTES);
    }
    for (int b = 0; b < BLOCKS; b++) {
        CHECK(enc[b * IMA_ADPCM_BLOCK_BYTES + 3] == 0, "block %d reserved byte", b);
        CHECK(enc[b * IMA_ADPCM_BLOCK_BYTES + 2] <= 88, "block %d step index", b);
        decode_block(enc + b * IMA_ADPCM_BLOCK_BYTES, decoded + b * IMA_ADPCM_BLOCK_SAMPLES);
        CHECK(decoded[b * IMA_ADPCM_BLOCK_SAMPLES] == pcm[b * IMA_ADPCM_BLOCK_SAMPLES], "block %d first sample", b);
    }
    double snr = snr_db(pcm, decoded, N);
    printf("chirp SNR: %.1f dB\n", snr);
    CHECK(snr > 20, "SNR %.1f dB <= 20 dB", snr);

    // silence stays silent
    static int16_t zeros[IMA_ADPCM_BLOCK_SAMPLES], out[IMA_ADPCM_BLOCK_SAMPLES];
    uint8_t block[IMA_ADPCM_BLOCK_BYTES];
    ima_adpcm_init(&st);
    ima_adpcm_encode_block(&st, zeros, block);
    decode_block(block, out);
    int max_abs = 0;
    for (int i = 0; i < IMA_ADPCM_BLOCK_SAMPLES; i++) max_abs = abs(out[i]) > max_abs ? abs(out[i]) : max_abs;
    CHECK(max_abs <= 8, "silence decodes to |x| <= 8, got %d", max_abs);

    printf(failures ? "%d failure(s)\n" : "all tests passed\n", failures);
    return failures ? 1 : 0;
}
