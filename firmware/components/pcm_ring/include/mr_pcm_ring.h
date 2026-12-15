// Ring of the most recent PCM samples (the buffer lives in PSRAM on the pin). Not thread-safe: the caller locks.
// Pure C, unit-tested on the host (firmware/test_host/test_pcm_ring.c).
#pragma once
#include <stddef.h>
#include <stdint.h>

typedef struct {
    int16_t *buf;
    size_t cap;
    size_t head;   // next write position
    size_t count;  // valid samples, <= cap
} mr_pcm_ring_t;

void mr_pcm_ring_init(mr_pcm_ring_t *r, int16_t *buf, size_t cap);
// Appends, overwriting the oldest samples when full.
void mr_pcm_ring_write(mr_pcm_ring_t *r, const int16_t *src, size_t n);
// Copies up to n samples, starting `offset` samples into the window made of the `window` most recent samples
// (window is clamped to count). Returns the number copied.
size_t mr_pcm_ring_copy_recent(const mr_pcm_ring_t *r, size_t window, size_t offset, int16_t *dst, size_t n);
