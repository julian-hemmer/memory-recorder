// Host unit test of the recent-PCM ring.
#include "mr_pcm_ring.h"
#include "test_util.h"

static void seq(int16_t *buf, int n, int first) {
    for (int i = 0; i < n; i++) {
        buf[i] = (int16_t)(first + i);
    }
}

int main(void) {
    int16_t storage[10];
    int16_t src[32];
    int16_t out[32];
    mr_pcm_ring_t r;
    mr_pcm_ring_init(&r, storage, 10);

    CHECK(mr_pcm_ring_copy_recent(&r, 5, 0, out, 5) == 0, "empty ring copies nothing");

    seq(src, 4, 0);  // 0..3
    mr_pcm_ring_write(&r, src, 4);
    CHECK(r.count == 4, "count %zu", r.count);
    size_t n = mr_pcm_ring_copy_recent(&r, 100, 0, out, 32);  // window clamped to count
    CHECK(n == 4 && out[0] == 0 && out[3] == 3, "partial ring: n=%zu", n);

    seq(src, 9, 4);  // 4..12: wraps, ring now holds 3..12
    mr_pcm_ring_write(&r, src, 9);
    CHECK(r.count == 10 && r.head == 3, "after wrap count=%zu head=%zu", r.count, r.head);
    n = mr_pcm_ring_copy_recent(&r, 10, 0, out, 32);
    CHECK(n == 10, "full copy n=%zu", n);
    for (int i = 0; i < 10; i++) {
        CHECK(out[i] == 3 + i, "full copy [%d]=%d", i, out[i]);
    }

    // window of the 6 most recent (7..12), from offset 2, 3 samples: 9, 10, 11
    n = mr_pcm_ring_copy_recent(&r, 6, 2, out, 3);
    CHECK(n == 3 && out[0] == 9 && out[2] == 11, "window/offset: n=%zu %d..%d", n, out[0], out[2]);
    // asking past the window end is clamped
    n = mr_pcm_ring_copy_recent(&r, 6, 4, out, 10);
    CHECK(n == 2 && out[0] == 11 && out[1] == 12, "clamped tail: n=%zu", n);
    CHECK(mr_pcm_ring_copy_recent(&r, 6, 6, out, 10) == 0, "offset at window end");

    // a write larger than the ring keeps only the last samples
    seq(src, 25, 100);  // 100..124 -> ring holds 115..124
    mr_pcm_ring_write(&r, src, 25);
    n = mr_pcm_ring_copy_recent(&r, 10, 0, out, 10);
    CHECK(n == 10 && out[0] == 115 && out[9] == 124, "oversized write: %d..%d", out[0], out[9]);

    printf("%s: pcm_ring\n", failures ? "FAILED" : "ok");
    return failures ? 1 : 0;
}
