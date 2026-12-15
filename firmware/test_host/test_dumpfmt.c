// Host unit test of the USB dump framing: CRC-32, base64, line formats.
#include <string.h>

#include "mr_crc32.h"
#include "mr_dumpfmt.h"
#include "test_util.h"

int main(void) {
    // CRC-32 check value, and chaining like zlib
    CHECK(mr_crc32(0, "123456789", 9) == 0xCBF43926u, "crc32 check value %08x", mr_crc32(0, "123456789", 9));
    CHECK(mr_crc32(mr_crc32(0, "1234", 4), "56789", 5) == 0xCBF43926u, "crc32 chaining");
    CHECK(mr_crc32(0, "", 0) == 0, "crc32 of nothing");

    // RFC 4648 test vectors
    const char *in[] = {"", "f", "fo", "foo", "foob", "fooba", "foobar"};
    const char *want[] = {"", "Zg==", "Zm8=", "Zm9v", "Zm9vYg==", "Zm9vYmE=", "Zm9vYmFy"};
    char b64[16];
    for (int i = 0; i < 7; i++) {
        size_t len = mr_b64_encode((const uint8_t *)in[i], strlen(in[i]), b64);
        CHECK(len == strlen(want[i]) && strcmp(b64, want[i]) == 0, "base64(%s) = %s", in[i], b64);
    }

    char line[MR_DUMP_LINE_MAX];
    size_t len = mr_dump_begin_line(line, sizeof line, 16000, 1000, 2);
    CHECK(len > 0 && strcmp(line, "MRDUMP BEGIN 1 16000 1000 2 512\n") == 0, "begin line: %s", line);

    int16_t s[3] = {1, -2, 0x1234};  // bytes 01 00 fe ff 34 12
    uint32_t total = 0;
    len = mr_dump_frame_line(line, sizeof line, 7, s, 3, &total);
    const uint8_t bytes[] = {0x01, 0x00, 0xfe, 0xff, 0x34, 0x12};
    char want_line[64];
    snprintf(want_line, sizeof want_line, "MRDUMP F 7 %08x AQD+/zQS\n", mr_crc32(0, bytes, 6));
    CHECK(len == strlen(want_line) && strcmp(line, want_line) == 0, "frame line: %s", line);
    CHECK(total == mr_crc32(0, bytes, 6), "running crc");

    // a full frame fits in MR_DUMP_LINE_MAX; too many samples or a small buffer is refused
    int16_t full[MR_DUMP_FRAME_SAMPLES + 1] = {0};
    CHECK(mr_dump_frame_line(line, sizeof line, 4294967295u, full, MR_DUMP_FRAME_SAMPLES, NULL) > 0, "full frame");
    CHECK(mr_dump_frame_line(line, sizeof line, 0, full, MR_DUMP_FRAME_SAMPLES + 1, NULL) == 0, "oversized frame");
    CHECK(mr_dump_frame_line(line, 20, 0, s, 3, NULL) == 0, "small buffer");

    len = mr_dump_end_line(line, sizeof line, 2, 0xdeadbeef);
    CHECK(len > 0 && strcmp(line, "MRDUMP END 2 deadbeef\n") == 0, "end line: %s", line);

    printf("%s: dumpfmt\n", failures ? "FAILED" : "ok");
    return failures ? 1 : 0;
}
