// WAV-compatible IMA ADPCM encoder (mono, 256-byte blocks = 505 samples).
// Must stay bit-exact with server/src/recorder/audio/codecs.py (tested by server/tests/test_firmware_adpcm.py).
#pragma once
#include <stdint.h>

#define IMA_ADPCM_BLOCK_BYTES 256
#define IMA_ADPCM_BLOCK_SAMPLES 505

typedef struct {
    int index;  // step index, carried from one block to the next
} ima_adpcm_state_t;

void ima_adpcm_init(ima_adpcm_state_t *st);

// Encode exactly IMA_ADPCM_BLOCK_SAMPLES samples into IMA_ADPCM_BLOCK_BYTES bytes.
// Header: int16 first sample (little-endian), uint8 step index, uint8 0; then 504 4-bit codes, low nibble first.
void ima_adpcm_encode_block(ima_adpcm_state_t *st, const int16_t *pcm, uint8_t *out);
