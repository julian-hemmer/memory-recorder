#include "mr_chunker.h"

#include <string.h>

#include "mr_crc32.h"

static void put_u16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

static void put_u32(uint8_t *p, uint32_t v) {
    put_u16(p, (uint16_t)v);
    put_u16(p + 2, (uint16_t)(v >> 16));
}

void mr_chunk_header_pack(const mr_chunk_header_t *h, uint8_t out[MR_CHUNK_HEADER_SIZE]) {
    put_u32(out + 0, h->boot_id);
    put_u32(out + 4, h->seq);
    put_u32(out + 8, (uint32_t)h->start_uptime_ms);
    put_u32(out + 12, (uint32_t)(h->start_uptime_ms >> 32));
    put_u32(out + 16, h->n_samples);
    put_u32(out + 20, h->payload_len);
    out[24] = h->codec;
    out[25] = h->flags;
    put_u16(out + 26, h->sample_rate);
    put_u32(out + 28, h->crc32);
}

void mr_chunker_init(mr_chunker_t *c, uint32_t boot_id, uint16_t sample_rate, uint8_t *payload,
                     uint32_t blocks_per_chunk, mr_chunk_ready_fn ready, void *ctx) {
    memset(c, 0, sizeof *c);
    c->boot_id = boot_id;
    c->sample_rate = sample_rate;
    c->payload = payload;
    c->blocks_per_chunk = blocks_per_chunk;
    c->ready = ready;
    c->ctx = ctx;
    ima_adpcm_init(&c->adpcm);
}

static void encode_block(mr_chunker_t *c) {
    ima_adpcm_encode_block(&c->adpcm, c->block, c->payload + (size_t)c->blocks * IMA_ADPCM_BLOCK_BYTES);
    c->blocks++;
    c->fill = 0;
}

static void emit(mr_chunker_t *c) {
    mr_chunk_header_t h = {
        .boot_id = c->boot_id,
        .seq = c->next_seq++,
        .start_uptime_ms = c->start_ms,
        .n_samples = c->n_samples,
        .payload_len = c->blocks * IMA_ADPCM_BLOCK_BYTES,
        .codec = MR_CODEC_IMA_ADPCM_256,
        .flags = c->flags,
        .sample_rate = c->sample_rate,
    };
    h.crc32 = mr_crc32(0, c->payload, h.payload_len);
    c->open = false;
    c->ready(&h, c->payload, c->ctx);
}

void mr_chunker_flush(mr_chunker_t *c) {
    if (!c->open) {
        return;
    }
    if (c->fill > 0) {
        memset(c->block + c->fill, 0, (IMA_ADPCM_BLOCK_SAMPLES - c->fill) * sizeof(int16_t));
        encode_block(c);
    }
    emit(c);
}

void mr_chunker_push(mr_chunker_t *c, const int16_t *pcm, size_t n, uint64_t first_ms, bool gap_before) {
    if (gap_before) {
        mr_chunker_flush(c);
        c->next_flags |= MR_CHUNK_FLAG_GAP_BEFORE;
    }
    size_t i = 0;
    while (i < n) {
        if (!c->open) {
            c->open = true;
            c->start_ms = first_ms + (uint64_t)i * 1000 / c->sample_rate;
            c->flags = c->next_flags;
            c->next_flags = 0;
            c->n_samples = 0;
            c->blocks = 0;
            c->fill = 0;
        }
        size_t take = IMA_ADPCM_BLOCK_SAMPLES - c->fill;
        if (take > n - i) {
            take = n - i;
        }
        memcpy(c->block + c->fill, pcm + i, take * sizeof(int16_t));
        c->fill += (uint32_t)take;
        c->n_samples += (uint32_t)take;
        i += take;
        if (c->fill == IMA_ADPCM_BLOCK_SAMPLES) {
            encode_block(c);
            if (c->blocks == c->blocks_per_chunk) {
                emit(c);
            }
        }
    }
}
