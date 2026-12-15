// Host unit test of the chunker: cutting, dating, gaps, flush, header layout, and the audio itself.
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "adpcm_ref.h"
#include "mr_chunker.h"
#include "mr_crc32.h"
#include "test_util.h"

enum { RATE = 16000, BPC = 4, CHUNK_SAMPLES = BPC * IMA_ADPCM_BLOCK_SAMPLES, MAX_CHUNKS = 16 };

typedef struct {
    int n;
    mr_chunk_header_t h[MAX_CHUNKS];
    uint8_t payload[MAX_CHUNKS][BPC * IMA_ADPCM_BLOCK_BYTES];
} sink_t;

static void on_chunk(const mr_chunk_header_t *h, const uint8_t *payload, void *ctx) {
    sink_t *s = ctx;
    if (s->n < MAX_CHUNKS) {
        s->h[s->n] = *h;
        memcpy(s->payload[s->n], payload, h->payload_len);
        s->n++;
    }
}

static uint8_t buf[BPC * IMA_ADPCM_BLOCK_BYTES];

static void setup(mr_chunker_t *c, sink_t *s) {
    memset(s, 0, sizeof *s);
    mr_chunker_init(c, 0xC0FFEE, RATE, buf, BPC, on_chunk, s);
}

// Pushes n samples in 320-sample reads, dated by a sample clock starting at t0_ms.
static void push_reads(mr_chunker_t *c, const int16_t *pcm, int n, uint64_t t0_ms) {
    for (int i = 0; i < n; i += 320) {
        int len = n - i < 320 ? n - i : 320;
        mr_chunker_push(c, pcm + i, (size_t)len, t0_ms + (uint64_t)i * 1000 / RATE, false);
    }
}

static void check_chunk(const sink_t *s, int k, uint32_t seq, uint32_t n_samples, uint64_t start, uint8_t flags) {
    const mr_chunk_header_t *h = &s->h[k];
    uint32_t blocks = (n_samples + IMA_ADPCM_BLOCK_SAMPLES - 1) / IMA_ADPCM_BLOCK_SAMPLES;
    CHECK(h->seq == seq, "chunk %d seq %u, want %u", k, h->seq, seq);
    CHECK(h->n_samples == n_samples, "chunk %d n_samples %u, want %u", k, h->n_samples, n_samples);
    CHECK(h->payload_len == blocks * IMA_ADPCM_BLOCK_BYTES, "chunk %d payload_len %u", k, h->payload_len);
    CHECK(h->start_uptime_ms == start, "chunk %d start %llu, want %llu", k, (unsigned long long)h->start_uptime_ms,
          (unsigned long long)start);
    CHECK(h->flags == flags, "chunk %d flags %u, want %u", k, h->flags, flags);
    CHECK(h->boot_id == 0xC0FFEE && h->codec == MR_CODEC_IMA_ADPCM_256 && h->sample_rate == RATE, "chunk %d ids", k);
    CHECK(h->crc32 == mr_crc32(0, s->payload[k], h->payload_len), "chunk %d crc", k);
}

int main(void) {
    static int16_t pcm[CHUNK_SAMPLES * 3];
    static int16_t decoded[CHUNK_SAMPLES * 3];
    const int n = CHUNK_SAMPLES * 2 + 700;  // 2 full chunks and a partial one
    for (int i = 0; i < n; i++) {
        double t = (double)i / RATE;
        pcm[i] = (int16_t)(12000 * sin(2 * M_PI * (200 * t + 800 * t * t)));
    }
    mr_chunker_t c;
    sink_t s;

    // full chunks, then flush closes the partial one
    setup(&c, &s);
    push_reads(&c, pcm, n, 1000);
    CHECK(s.n == 2, "2 full chunks before flush, got %d", s.n);
    mr_chunker_flush(&c);
    CHECK(s.n == 3, "flush closes the partial chunk, got %d", s.n);
    check_chunk(&s, 0, 0, CHUNK_SAMPLES, 1000, 0);
    check_chunk(&s, 1, 1, CHUNK_SAMPLES, 1000 + CHUNK_SAMPLES * 1000 / RATE, 0);
    check_chunk(&s, 2, 2, 700, 1000 + 2 * CHUNK_SAMPLES * 1000 / RATE, 0);
    mr_chunker_flush(&c);
    CHECK(s.n == 3, "flush with nothing open emits nothing");

    // the audio survives: decode every block, compare with the input
    int out = 0;
    for (int k = 0; k < s.n; k++) {
        for (uint32_t b = 0; b < s.h[k].payload_len / IMA_ADPCM_BLOCK_BYTES; b++) {
            decode_block(s.payload[k] + b * IMA_ADPCM_BLOCK_BYTES, decoded + out);
            CHECK(decoded[out] == pcm[out], "block at sample %d: first sample is exact", out);
            out += IMA_ADPCM_BLOCK_SAMPLES;
        }
    }
    double sig = 0, err = 0;
    for (int i = 0; i < n; i++) {
        sig += (double)pcm[i] * pcm[i];
        err += ((double)pcm[i] - decoded[i]) * ((double)pcm[i] - decoded[i]);
    }
    double snr = 10 * log10(sig / (err > 0 ? err : 1e-9));
    CHECK(snr > 20, "decoded SNR %.1f dB", snr);
    for (int i = n; i < out; i++) {
        CHECK(abs(decoded[i]) < 2000, "padding decodes near zero (sample %d = %d)", i, decoded[i]);
    }

    // one big push spanning several chunks dates each chunk inside it
    setup(&c, &s);
    mr_chunker_push(&c, pcm, CHUNK_SAMPLES * 2 + 10, 500, false);
    CHECK(s.n == 2, "big push: %d chunks", s.n);
    check_chunk(&s, 1, 1, CHUNK_SAMPLES, 500 + CHUNK_SAMPLES * 1000 / RATE, 0);

    // a gap closes the open chunk; only the next chunk is flagged, and it is dated by the new reads
    setup(&c, &s);
    push_reads(&c, pcm, 1000, 0);
    mr_chunker_push(&c, pcm, 320, 9000, true);
    CHECK(s.n == 1, "gap closed the open chunk");
    check_chunk(&s, 0, 0, 1000, 0, 0);
    push_reads(&c, pcm + 320, CHUNK_SAMPLES * 2 - 320, 9020);
    CHECK(s.n == 3, "after the gap: %d chunks", s.n);
    check_chunk(&s, 1, 1, CHUNK_SAMPLES, 9000, MR_CHUNK_FLAG_GAP_BEFORE);
    check_chunk(&s, 2, 2, CHUNK_SAMPLES, 9000 + CHUNK_SAMPLES * 1000 / RATE, 0);

    // a gap with nothing open still flags the next chunk
    setup(&c, &s);
    mr_chunker_push(&c, pcm, 0, 0, true);
    push_reads(&c, pcm, CHUNK_SAMPLES, 42);
    CHECK(s.n == 1 && s.h[0].flags == MR_CHUNK_FLAG_GAP_BEFORE, "gap before the first chunk");

    // wire layout, docs/protocol/ble.md offsets
    mr_chunk_header_t h = {0x04030201, 0x08070605, 0x100F0E0D0C0B0A09ull, 0x14131211, 0x18171615, 1, 1,
                           16000,      0x1F1E1D1C};
    uint8_t raw[MR_CHUNK_HEADER_SIZE];
    mr_chunk_header_pack(&h, raw);
    const uint8_t want[MR_CHUNK_HEADER_SIZE] = {1,  2,  3,    4,    5,    6,    7,    8,    9,    10,  11,
                                                12, 13, 14,   15,   16,   17,   18,   19,   20,   21,  22,
                                                23, 24, 0x01, 0x01, 0x80, 0x3E, 0x1C, 0x1D, 0x1E, 0x1F};
    CHECK(memcmp(raw, want, sizeof want) == 0, "header layout");

    printf("%s: chunker (SNR %.1f dB)\n", failures ? "FAILED" : "ok", snr);
    return failures ? 1 : 0;
}
