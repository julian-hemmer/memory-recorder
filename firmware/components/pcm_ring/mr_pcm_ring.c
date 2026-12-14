#include "mr_pcm_ring.h"

#include <string.h>

void mr_pcm_ring_init(mr_pcm_ring_t *r, int16_t *buf, size_t cap) {
    r->buf = buf;
    r->cap = cap;
    r->head = 0;
    r->count = 0;
}

void mr_pcm_ring_write(mr_pcm_ring_t *r, const int16_t *src, size_t n) {
    if (n >= r->cap) {  // only the last cap samples survive
        src += n - r->cap;
        n = r->cap;
    }
    size_t first = r->cap - r->head < n ? r->cap - r->head : n;
    memcpy(r->buf + r->head, src, first * sizeof(int16_t));
    memcpy(r->buf, src + first, (n - first) * sizeof(int16_t));
    r->head = (r->head + n) % r->cap;
    r->count = r->count + n > r->cap ? r->cap : r->count + n;
}

size_t mr_pcm_ring_copy_recent(const mr_pcm_ring_t *r, size_t window, size_t offset, int16_t *dst, size_t n) {
    if (window > r->count) {
        window = r->count;
    }
    if (offset >= window) {
        return 0;
    }
    if (n > window - offset) {
        n = window - offset;
    }
    size_t start = (r->head + r->cap - window + offset) % r->cap;
    size_t first = r->cap - start < n ? r->cap - start : n;
    memcpy(dst, r->buf + start, first * sizeof(int16_t));
    memcpy(dst + first, r->buf, (n - first) * sizeof(int16_t));
    return n;
}
