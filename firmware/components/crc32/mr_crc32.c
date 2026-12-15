#include "mr_crc32.h"

static uint32_t s_table[256];
static int s_ready;

static void init_table(void) {
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int k = 0; k < 8; k++) {
            c = (c & 1) ? 0xEDB88320u ^ (c >> 1) : c >> 1;
        }
        s_table[i] = c;
    }
    s_ready = 1;
}

uint32_t mr_crc32(uint32_t crc, const void *data, size_t len) {
    if (!s_ready) {  // idempotent: a race only computes the same table twice
        init_table();
    }
    const uint8_t *p = data;
    uint32_t c = crc ^ 0xFFFFFFFFu;
    while (len--) {
        c = s_table[(c ^ *p++) & 0xFF] ^ (c >> 8);
    }
    return c ^ 0xFFFFFFFFu;
}
