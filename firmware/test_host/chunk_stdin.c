// Host tool: raw s16le mono on stdin -> chunk streams (32-byte header + payload, one after the other) on stdout.
// Used by relay/tests/test_firmware_chunker.py to parse the C chunker's output with the relay's own code.
//
//   chunk_stdin BOOT_ID BLOCKS_PER_CHUNK [GAP_AT_SAMPLE]
//
// Samples are pushed in 320-sample reads dated from uptime 5000 ms. With GAP_AT_SAMPLE, the read starting at or
// after that sample is pushed with gap_before and dated 700 ms later (audio lost). The open chunk is flushed at EOF.
#include <stdio.h>
#include <stdlib.h>

#include "mr_chunker.h"

static void on_chunk(const mr_chunk_header_t *h, const uint8_t *payload, void *ctx) {
    (void)ctx;
    uint8_t raw[MR_CHUNK_HEADER_SIZE];
    mr_chunk_header_pack(h, raw);
    fwrite(raw, 1, sizeof raw, stdout);
    fwrite(payload, 1, h->payload_len, stdout);
}

int main(int argc, char **argv) {
    if (argc < 3) {
        fprintf(stderr, "usage: chunk_stdin BOOT_ID BLOCKS_PER_CHUNK [GAP_AT_SAMPLE]\n");
        return 2;
    }
    uint32_t boot_id = (uint32_t)strtoul(argv[1], NULL, 0);
    uint32_t bpc = (uint32_t)strtoul(argv[2], NULL, 0);
    long gap_at = argc > 3 ? strtol(argv[3], NULL, 0) : -1;
    uint8_t *payload = malloc((size_t)bpc * IMA_ADPCM_BLOCK_BYTES);
    if (!payload || bpc == 0) {
        return 1;
    }
    mr_chunker_t c;
    mr_chunker_init(&c, boot_id, 16000, payload, bpc, on_chunk, NULL);
    int16_t pcm[320];
    size_t n;
    long pos = 0;
    uint64_t lost_ms = 0;
    while ((n = fread(pcm, sizeof(int16_t), 320, stdin)) > 0) {
        bool gap = gap_at >= 0 && pos >= gap_at && lost_ms == 0;
        if (gap) {
            lost_ms = 700;
        }
        mr_chunker_push(&c, pcm, n, 5000 + lost_ms + (uint64_t)pos * 1000 / 16000, gap);
        pos += (long)n;
    }
    mr_chunker_flush(&c);
    free(payload);
    return 0;
}
