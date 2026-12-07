// Host tool: raw s16le mono on stdin -> IMA ADPCM blocks on stdout (last block zero-padded).
// gcc -O2 -I../include ../ima_adpcm.c encode_stdin.c -o encode_stdin
#include <stdio.h>
#include <string.h>
#include "ima_adpcm.h"

int main(void) {
    ima_adpcm_state_t st;
    ima_adpcm_init(&st);
    int16_t pcm[IMA_ADPCM_BLOCK_SAMPLES];
    uint8_t out[IMA_ADPCM_BLOCK_BYTES];
    size_t n;
    while ((n = fread(pcm, sizeof(int16_t), IMA_ADPCM_BLOCK_SAMPLES, stdin)) > 0) {
        if (n < IMA_ADPCM_BLOCK_SAMPLES) memset(pcm + n, 0, (IMA_ADPCM_BLOCK_SAMPLES - n) * sizeof(int16_t));
        ima_adpcm_encode_block(&st, pcm, out);
        fwrite(out, 1, sizeof out, stdout);
    }
    return 0;
}
