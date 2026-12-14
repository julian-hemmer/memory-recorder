// Cuts the PCM stream into chunks of IMA ADPCM blocks (docs/protocol/ble.md, "Chunks").
// Pure C (no ESP-IDF calls) so it is unit-tested on the host (firmware/test_host/test_chunker.c), and its header
// layout is checked against the relay's parser (relay/tests/test_firmware_chunker.py).
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "ima_adpcm.h"

#define MR_CHUNK_HEADER_SIZE 32
#define MR_CODEC_PCM_S16LE 0
#define MR_CODEC_IMA_ADPCM_256 1
#define MR_CHUNK_FLAG_GAP_BEFORE 0x01

typedef struct {
    uint32_t boot_id;
    uint32_t seq;              // 0, 1, 2… per boot, never reused
    uint64_t start_uptime_ms;  // of the first sample
    uint32_t n_samples;        // real samples; the last block may be zero-padded
    uint32_t payload_len;      // blocks × 256
    uint8_t codec;             // MR_CODEC_*
    uint8_t flags;             // MR_CHUNK_FLAG_*
    uint16_t sample_rate;
    uint32_t crc32;  // of the payload
} mr_chunk_header_t;

// The 32-byte little-endian wire form.
void mr_chunk_header_pack(const mr_chunk_header_t *h, uint8_t out[MR_CHUNK_HEADER_SIZE]);

// Called with each finished chunk. payload stays valid only during the call.
typedef void (*mr_chunk_ready_fn)(const mr_chunk_header_t *h, const uint8_t *payload, void *ctx);

typedef struct {
    // settings
    uint32_t boot_id;
    uint16_t sample_rate;
    uint32_t blocks_per_chunk;
    uint8_t *payload;  // blocks_per_chunk × IMA_ADPCM_BLOCK_BYTES, owned by the caller
    mr_chunk_ready_fn ready;
    void *ctx;
    // state
    uint32_t next_seq;
    bool open;
    uint8_t flags;       // of the open chunk
    uint8_t next_flags;  // for the next chunk
    uint64_t start_ms;
    uint32_t n_samples;
    uint32_t blocks;  // complete blocks in payload
    uint32_t fill;    // samples waiting in block
    int16_t block[IMA_ADPCM_BLOCK_SAMPLES];
    ima_adpcm_state_t adpcm;
} mr_chunker_t;

void mr_chunker_init(mr_chunker_t *c, uint32_t boot_id, uint16_t sample_rate, uint8_t *payload,
                     uint32_t blocks_per_chunk, mr_chunk_ready_fn ready, void *ctx);

// Appends samples. first_ms is the uptime of pcm[0]; it is used to date a chunk that starts inside this call.
// gap_before: audio was lost just before pcm[0]. The open chunk is closed first (its timeline must stay
// contiguous) and the next one is flagged GAP_BEFORE.
void mr_chunker_push(mr_chunker_t *c, const int16_t *pcm, size_t n, uint64_t first_ms, bool gap_before);

// Closes the open chunk now (zero-pads its last block), e.g. on mute. No-op when nothing is open.
void mr_chunker_flush(mr_chunker_t *c);
