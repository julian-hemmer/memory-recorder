// The pin's chunk buffer: one mr_chunkbuf_t in PSRAM behind a mutex, shared by the capture task (put) and the
// BLE host task (find, read, ack). Every call is atomic; a chunk overwritten between two reads makes the next read
// return 0, never bytes from another chunk.
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"
#include "mr_chunkbuf.h"

// Takes the largest free PSRAM block minus reserve_bytes, for chunks of up to max_payload bytes.
esp_err_t mr_chunkstore_init(size_t max_payload, size_t reserve_bytes);

// *was_empty (may be NULL) tells whether no chunk was waiting before this one (Status is then notified).
mr_chunkbuf_put_result_t mr_chunkstore_put(const mr_chunk_header_t *h, const uint8_t *payload, bool *was_empty);
bool mr_chunkstore_find_from(uint32_t from_seq, uint32_t *seq, uint32_t *stream_len);
size_t mr_chunkstore_read(uint32_t seq, size_t offset, uint8_t *dst, size_t n);
bool mr_chunkstore_ack(uint32_t seq);
void mr_chunkstore_status(mr_chunkbuf_status_t *st);
