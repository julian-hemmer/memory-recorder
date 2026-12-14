// Host unit test of the chunk buffer: the scenarios of relay/tests/test_fake_pin.py, plus slots and slices.
#include <string.h>

#include "mr_chunkbuf.h"
#include "mr_crc32.h"
#include "test_util.h"

enum { MAX_PAYLOAD = 4 * 256, SLOT = MR_CHUNK_HEADER_SIZE + MAX_PAYLOAD, CAP = 8 };

static uint8_t mem[CAP * SLOT];
static mr_chunkbuf_slot_t slots[CAP];
static uint8_t payload[MAX_PAYLOAD + 256];
static uint32_t next_seq;

static void setup(mr_chunkbuf_t *b, uint16_t capacity) {
    mr_chunkbuf_init(b, mem, SLOT, slots, capacity);
    next_seq = 0;
}

static mr_chunk_header_t header(uint32_t seq, uint32_t payload_len) {
    mr_chunk_header_t h = {.boot_id = 0x3F9A01C2,
                           .seq = seq,
                           .start_uptime_ms = 10005ull * seq,
                           .n_samples = payload_len / 256 * 505,
                           .payload_len = payload_len,
                           .codec = MR_CODEC_IMA_ADPCM_256,
                           .sample_rate = 16000};
    for (uint32_t i = 0; i < payload_len; i++) {
        payload[i] = (uint8_t)(seq * 31 + i);
    }
    h.crc32 = mr_crc32(0, payload, payload_len);
    return h;
}

// Records one chunk, as the capture does every 10 s.
static mr_chunkbuf_put_result_t record(mr_chunkbuf_t *b, uint32_t payload_len) {
    mr_chunk_header_t h = header(next_seq++, payload_len);
    return mr_chunkbuf_put(b, &h, payload);
}

// GET from_seq + reading the stream in 241-byte Data frames, as the BLE side will. Returns the seq or -1.
static long download(const mr_chunkbuf_t *b, uint32_t from_seq, uint8_t *stream, uint32_t *len) {
    uint32_t seq;
    if (!mr_chunkbuf_find_from(b, from_seq, &seq, len)) {
        return -1;
    }
    size_t off = 0, got;
    while ((got = mr_chunkbuf_read(b, seq, off, stream + off, 241)) > 0) {
        off += got;
    }
    CHECK(off == *len, "read %zu of %u bytes", off, *len);
    return (long)seq;
}

static void status(const mr_chunkbuf_t *b, mr_chunkbuf_status_t *st) {
    mr_chunkbuf_get_status(b, st);
}

int main(void) {
    mr_chunkbuf_t b;
    mr_chunkbuf_status_t st;
    static uint8_t stream[SLOT];
    uint32_t len;

    // empty buffer
    setup(&b, CAP);
    status(&b, &st);
    CHECK(st.ready_chunks == 0 && st.capacity_chunks == CAP && st.dropped_chunks == 0, "empty status");
    CHECK(download(&b, 0, stream, &len) == -1, "GET on an empty buffer: NOT_FOUND");

    // test_get_ack_loop_downloads_everything_in_order
    setup(&b, CAP);
    for (int i = 0; i < 3; i++) {
        CHECK(record(&b, MAX_PAYLOAD) == MR_CHUNKBUF_STORED, "store %d", i);
    }
    status(&b, &st);
    CHECK(st.oldest_seq == 0 && st.newest_seq == 2 && st.ready_chunks == 3, "status after 3: %u %u %u", st.oldest_seq,
          st.newest_seq, st.ready_chunks);
    uint32_t want = 0, from = 0;
    long seq;
    while ((seq = download(&b, from, stream, &len)) >= 0) {
        CHECK(seq == want, "downloaded %ld, want %u", seq, want);
        mr_chunk_header_t h = header((uint32_t)seq, MAX_PAYLOAD);
        uint8_t raw[MR_CHUNK_HEADER_SIZE];
        mr_chunk_header_pack(&h, raw);
        CHECK(len == MR_CHUNK_HEADER_SIZE + MAX_PAYLOAD, "stream length %u", len);
        CHECK(memcmp(stream, raw, sizeof raw) == 0, "chunk %ld header bytes", seq);
        CHECK(memcmp(stream + MR_CHUNK_HEADER_SIZE, payload, MAX_PAYLOAD) == 0, "chunk %ld payload bytes", seq);
        CHECK(mr_chunkbuf_ack(&b, (uint32_t)seq), "ACK %ld", seq);
        from = (uint32_t)seq + 1;
        want++;
    }
    CHECK(want == 3, "downloaded %u chunks", want);
    status(&b, &st);
    CHECK(st.ready_chunks == 0, "all ACKed");

    // test_chunk_stays_until_acked
    setup(&b, CAP);
    record(&b, MAX_PAYLOAD);
    CHECK(download(&b, 0, stream, &len) == 0 && download(&b, 0, stream, &len) == 0, "GET twice without ACK");

    // test_full_buffer_drops_oldest_and_keeps_numbering
    setup(&b, 2);
    CHECK(record(&b, MAX_PAYLOAD) == MR_CHUNKBUF_STORED && record(&b, MAX_PAYLOAD) == MR_CHUNKBUF_STORED, "fill");
    CHECK(record(&b, MAX_PAYLOAD) == MR_CHUNKBUF_STORED_DROPPED_OLDEST, "third drops");
    CHECK(record(&b, MAX_PAYLOAD) == MR_CHUNKBUF_STORED_DROPPED_OLDEST, "fourth drops");
    status(&b, &st);
    CHECK(st.oldest_seq == 2 && st.newest_seq == 3 && st.dropped_chunks == 2, "after drops: %u %u %u", st.oldest_seq,
          st.newest_seq, st.dropped_chunks);
    CHECK(download(&b, 0, stream, &len) == 2, "GET 0 gives the oldest kept chunk");

    // test_sleep_and_bad_requests (buffer part): ACK of an unknown seq
    CHECK(!mr_chunkbuf_ack(&b, 99), "ACK 99: NOT_FOUND");
    CHECK(mr_chunkbuf_ack(&b, 2) && !mr_chunkbuf_ack(&b, 2), "second ACK of the same seq: NOT_FOUND");

    // an ACK in the middle leaves a hole that the next chunk fills without dropping
    setup(&b, 3);
    for (int i = 0; i < 3; i++) {
        record(&b, MAX_PAYLOAD);
    }
    CHECK(mr_chunkbuf_ack(&b, 1), "ACK 1");
    CHECK(download(&b, 1, stream, &len) == 2, "GET 1 skips the hole");
    CHECK(record(&b, MAX_PAYLOAD) == MR_CHUNKBUF_STORED, "seq 3 fills the hole");
    status(&b, &st);
    CHECK(st.oldest_seq == 0 && st.newest_seq == 3 && st.ready_chunks == 3 && st.dropped_chunks == 0,
          "after hole: %u %u %u %u", st.oldest_seq, st.newest_seq, st.ready_chunks, st.dropped_chunks);
    CHECK(record(&b, MAX_PAYLOAD) == MR_CHUNKBUF_STORED_DROPPED_OLDEST, "then full again");
    CHECK(download(&b, 0, stream, &len) == 2, "seq 0 was the one dropped");

    // a partial chunk (flush) keeps its own length; reads past the end and of a freed chunk give nothing
    setup(&b, CAP);
    record(&b, 256);
    CHECK(download(&b, 0, stream, &len) == 0 && len == MR_CHUNK_HEADER_SIZE + 256, "partial chunk length %u", len);
    CHECK(mr_chunkbuf_read(&b, 0, len, stream, 10) == 0, "read past the end");
    CHECK(mr_chunkbuf_read(&b, 0, len - 3, stream, 10) == 3, "read clamped to the end");
    mr_chunkbuf_ack(&b, 0);
    CHECK(mr_chunkbuf_read(&b, 0, 0, stream, 10) == 0, "read of a freed chunk");

    // a payload larger than a slot is refused; a zero-capacity buffer stores nothing
    setup(&b, CAP);
    CHECK(record(&b, MAX_PAYLOAD + 256) == MR_CHUNKBUF_TOO_BIG, "too big");
    setup(&b, 0);
    CHECK(record(&b, 256) == MR_CHUNKBUF_TOO_BIG, "capacity 0");

    // capacity from a memory size
    CHECK(mr_chunkbuf_capacity_for(10 * (SLOT + sizeof(mr_chunkbuf_slot_t)), SLOT) == 10, "capacity_for");
    CHECK(mr_chunkbuf_slot_size(81152) == 81184, "slot size of a 10 s chunk");

    printf("%s: chunkbuf\n", failures ? "FAILED" : "ok");
    return failures ? 1 : 0;
}
