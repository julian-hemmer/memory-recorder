#include "mr_chunkbuf.h"

#include <string.h>

size_t mr_chunkbuf_slot_size(size_t max_payload) {
    return MR_CHUNK_HEADER_SIZE + max_payload;
}

uint16_t mr_chunkbuf_capacity_for(size_t bytes, size_t slot_size) {
    size_t n = bytes / (slot_size + sizeof(mr_chunkbuf_slot_t));
    return (uint16_t)(n > UINT16_MAX ? UINT16_MAX : n);
}

void mr_chunkbuf_init(mr_chunkbuf_t *b, uint8_t *mem, size_t slot_size, mr_chunkbuf_slot_t *slots, uint16_t capacity) {
    b->mem = mem;
    b->slot_size = slot_size;
    b->slots = slots;
    b->capacity = capacity;
    b->count = 0;
    b->dropped = 0;
    memset(slots, 0, capacity * sizeof *slots);
}

static bool used(const mr_chunkbuf_slot_t *s) {
    return s->stream_len != 0;
}

// Index of the used slot with the smallest seq >= from_seq, or -1.
static int oldest_from(const mr_chunkbuf_t *b, uint32_t from_seq) {
    int best = -1;
    for (int i = 0; i < b->capacity; i++) {
        const mr_chunkbuf_slot_t *s = &b->slots[i];
        if (used(s) && s->seq >= from_seq && (best < 0 || s->seq < b->slots[best].seq)) {
            best = i;
        }
    }
    return best;
}

static int find(const mr_chunkbuf_t *b, uint32_t seq) {
    for (int i = 0; i < b->capacity; i++) {
        if (used(&b->slots[i]) && b->slots[i].seq == seq) {
            return i;
        }
    }
    return -1;
}

mr_chunkbuf_put_result_t mr_chunkbuf_put(mr_chunkbuf_t *b, const mr_chunk_header_t *h, const uint8_t *payload) {
    if (b->capacity == 0 || MR_CHUNK_HEADER_SIZE + (size_t)h->payload_len > b->slot_size) {
        return MR_CHUNKBUF_TOO_BIG;
    }
    mr_chunkbuf_put_result_t result = MR_CHUNKBUF_STORED;
    int slot = -1;
    if (b->count == b->capacity) {
        slot = oldest_from(b, 0);
        b->slots[slot].stream_len = 0;
        b->count--;
        b->dropped++;
        result = MR_CHUNKBUF_STORED_DROPPED_OLDEST;
    } else {
        for (int i = 0; i < b->capacity && slot < 0; i++) {
            if (!used(&b->slots[i])) {
                slot = i;
            }
        }
    }
    uint8_t *dst = b->mem + (size_t)slot * b->slot_size;
    mr_chunk_header_pack(h, dst);
    memcpy(dst + MR_CHUNK_HEADER_SIZE, payload, h->payload_len);
    b->slots[slot].seq = h->seq;
    b->slots[slot].stream_len = MR_CHUNK_HEADER_SIZE + h->payload_len;
    b->count++;
    return result;
}

bool mr_chunkbuf_find_from(const mr_chunkbuf_t *b, uint32_t from_seq, uint32_t *seq, uint32_t *stream_len) {
    int i = oldest_from(b, from_seq);
    if (i < 0) {
        return false;
    }
    *seq = b->slots[i].seq;
    *stream_len = b->slots[i].stream_len;
    return true;
}

size_t mr_chunkbuf_read(const mr_chunkbuf_t *b, uint32_t seq, size_t offset, uint8_t *dst, size_t n) {
    int i = find(b, seq);
    if (i < 0 || offset >= b->slots[i].stream_len) {
        return 0;
    }
    if (n > b->slots[i].stream_len - offset) {
        n = b->slots[i].stream_len - offset;
    }
    memcpy(dst, b->mem + (size_t)i * b->slot_size + offset, n);
    return n;
}

bool mr_chunkbuf_ack(mr_chunkbuf_t *b, uint32_t seq) {
    int i = find(b, seq);
    if (i < 0) {
        return false;
    }
    b->slots[i].stream_len = 0;
    b->count--;
    return true;
}

void mr_chunkbuf_get_status(const mr_chunkbuf_t *b, mr_chunkbuf_status_t *st) {
    st->oldest_seq = 0;
    st->newest_seq = 0;
    bool any = false;
    for (int i = 0; i < b->capacity; i++) {
        const mr_chunkbuf_slot_t *s = &b->slots[i];
        if (!used(s)) {
            continue;
        }
        if (!any || s->seq < st->oldest_seq) {
            st->oldest_seq = s->seq;
        }
        if (!any || s->seq > st->newest_seq) {
            st->newest_seq = s->seq;
        }
        any = true;
    }
    st->ready_chunks = b->count;
    st->capacity_chunks = b->capacity;
    st->dropped_chunks = b->dropped;
}
