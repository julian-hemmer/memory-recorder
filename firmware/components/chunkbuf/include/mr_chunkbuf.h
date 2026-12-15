// Buffer of finished chunks waiting for the relay's ACK (docs/protocol/ble.md). Fixed-size slots, each holding a
// chunk's stream (32-byte header + payload) exactly as the Data frames carry it. When full, the oldest chunk is
// overwritten and counted as dropped; its seq is never reused, so the relay sees a missing seq.
// Pure C and not thread-safe: on the pin, use mr_chunkstore.h. Behaviour follows relay/src/relay/fake_pin.py
// (firmware/test_host/test_chunkbuf.c runs the same scenarios as relay/tests/test_fake_pin.py).
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "mr_chunker.h"

typedef struct {
    uint32_t seq;
    uint32_t stream_len;  // 0 = free slot
} mr_chunkbuf_slot_t;

typedef struct {
    uint8_t *mem;  // capacity × slot_size
    size_t slot_size;
    mr_chunkbuf_slot_t *slots;
    uint16_t capacity;
    uint16_t count;
    uint32_t dropped;
} mr_chunkbuf_t;

// The Status fields about the buffer. oldest_seq and newest_seq are 0 when the buffer is empty.
typedef struct {
    uint32_t oldest_seq;
    uint32_t newest_seq;
    uint16_t ready_chunks;
    uint16_t capacity_chunks;
    uint32_t dropped_chunks;
} mr_chunkbuf_status_t;

typedef enum {
    MR_CHUNKBUF_STORED = 0,
    MR_CHUNKBUF_STORED_DROPPED_OLDEST,  // the buffer was full
    MR_CHUNKBUF_TOO_BIG,                // payload larger than a slot: not stored
} mr_chunkbuf_put_result_t;

// Bytes of one slot for chunks of up to max_payload bytes.
size_t mr_chunkbuf_slot_size(size_t max_payload);
// How many slots (and their metadata) fit in `bytes`, at most 65535 (Status carries a u16).
uint16_t mr_chunkbuf_capacity_for(size_t bytes, size_t slot_size);

void mr_chunkbuf_init(mr_chunkbuf_t *b, uint8_t *mem, size_t slot_size, mr_chunkbuf_slot_t *slots, uint16_t capacity);

mr_chunkbuf_put_result_t mr_chunkbuf_put(mr_chunkbuf_t *b, const mr_chunk_header_t *h, const uint8_t *payload);

// Oldest chunk with seq >= from_seq (the GET request). Returns false when there is none.
bool mr_chunkbuf_find_from(const mr_chunkbuf_t *b, uint32_t from_seq, uint32_t *seq, uint32_t *stream_len);

// Copies up to n bytes of chunk `seq`'s stream from `offset`. Returns the number copied, 0 when the chunk is not
// (or no longer) in the buffer or offset is past its end.
size_t mr_chunkbuf_read(const mr_chunkbuf_t *b, uint32_t seq, size_t offset, uint8_t *dst, size_t n);

// Frees chunk `seq` (the ACK request). Returns false when it is not in the buffer (already freed: harmless).
bool mr_chunkbuf_ack(mr_chunkbuf_t *b, uint32_t seq);

void mr_chunkbuf_get_status(const mr_chunkbuf_t *b, mr_chunkbuf_status_t *st);
