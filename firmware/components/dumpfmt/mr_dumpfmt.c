#include "mr_dumpfmt.h"

#include <inttypes.h>
#include <stdio.h>

#include "mr_crc32.h"

static const char B64[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

size_t mr_b64_encode(const uint8_t *in, size_t n, char *out) {
    size_t o = 0;
    size_t i = 0;
    for (; i + 2 < n; i += 3) {
        uint32_t v = ((uint32_t)in[i] << 16) | ((uint32_t)in[i + 1] << 8) | in[i + 2];
        out[o++] = B64[(v >> 18) & 63];
        out[o++] = B64[(v >> 12) & 63];
        out[o++] = B64[(v >> 6) & 63];
        out[o++] = B64[v & 63];
    }
    if (i < n) {
        uint32_t v = (uint32_t)in[i] << 16;
        if (i + 1 < n) {
            v |= (uint32_t)in[i + 1] << 8;
        }
        out[o++] = B64[(v >> 18) & 63];
        out[o++] = B64[(v >> 12) & 63];
        out[o++] = i + 1 < n ? B64[(v >> 6) & 63] : '=';
        out[o++] = '=';
    }
    out[o] = '\0';
    return o;
}

static size_t fitted(int len, size_t size) {
    return len > 0 && (size_t)len < size ? (size_t)len : 0;
}

size_t mr_dump_begin_line(char *out, size_t size, uint32_t rate, uint32_t samples, uint32_t frames) {
    int len = snprintf(out, size, "MRDUMP BEGIN %d %" PRIu32 " %" PRIu32 " %" PRIu32 " %d\n", MR_DUMP_VERSION, rate,
                       samples, frames, MR_DUMP_FRAME_SAMPLES);
    return fitted(len, size);
}

size_t mr_dump_frame_line(char *out, size_t size, uint32_t index, const int16_t *samples, size_t n,
                          uint32_t *bytes_crc) {
    if (n > MR_DUMP_FRAME_SAMPLES) {
        return 0;
    }
    uint8_t bytes[MR_DUMP_FRAME_SAMPLES * 2];
    for (size_t i = 0; i < n; i++) {  // little-endian whatever the CPU
        uint16_t v = (uint16_t)samples[i];
        bytes[2 * i] = (uint8_t)(v & 0xFF);
        bytes[2 * i + 1] = (uint8_t)(v >> 8);
    }
    uint32_t crc = mr_crc32(0, bytes, 2 * n);
    if (bytes_crc) {
        *bytes_crc = mr_crc32(*bytes_crc, bytes, 2 * n);
    }
    int head = snprintf(out, size, "MRDUMP F %" PRIu32 " %08" PRIx32 " ", index, crc);
    if (head <= 0 || (size_t)head + 4 * ((2 * n + 2) / 3) + 2 > size) {
        return 0;
    }
    size_t len = (size_t)head + mr_b64_encode(bytes, 2 * n, out + head);
    out[len++] = '\n';
    out[len] = '\0';
    return len;
}

size_t mr_dump_end_line(char *out, size_t size, uint32_t frames, uint32_t total_crc) {
    int len = snprintf(out, size, "MRDUMP END %" PRIu32 " %08" PRIx32 "\n", frames, total_crc);
    return fitted(len, size);
}
