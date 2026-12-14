// Host tool: the pin's protocol code (ble_proto + chunkbuf) behind a line interface, so the relay's tests can run
// the FakePin scenarios on it (relay/tests/c_pin.py). Recording mimics the capture side of FakePin.
//
//   pin_sim CAPACITY_CHUNKS MTU
//
// One command per line; every answer ends with a line "end".
//   record N_SAMPLES PAYLOAD_HEX  ->  "chunk HEADER_HEX" (32 bytes) | "none" (muted)
//   overflow                      ->  (audio lost: the next chunk gets GAP_BEFORE)
//   write REQUEST_HEX|-           ->  "control RESPONSE_HEX", then "data FRAME_HEX"… or "sleep SECONDS"
//   status                        ->  "status STATUS_HEX"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "mr_chunkbuf.h"
#include "mr_crc32.h"
#include "mr_proto.h"

enum { MAX_PAYLOAD = 317 * 256 };

static mr_chunkbuf_t s_buf;
static mr_status_t s_status = {.state = MR_STATE_RECORDING, .boot_id = 0x3F9A01C2};
static uint32_t s_next_seq;
static bool s_gap;

static void print_hex(const char *tag, const uint8_t *p, size_t n) {
    printf("%s ", tag);
    for (size_t i = 0; i < n; i++) {
        printf("%02x", p[i]);
    }
    printf("\n");
}

static size_t parse_hex(const char *s, uint8_t *out, size_t max) {
    size_t n = 0;
    while (s[0] && s[1] && n < max && s[0] != '-') {
        unsigned v;
        if (sscanf(s, "%2x", &v) != 1) {
            break;
        }
        out[n++] = (uint8_t)v;
        s += 2;
    }
    return n;
}

static bool be_find(void *ctx, uint32_t from, uint32_t *seq, uint32_t *len) {
    return mr_chunkbuf_find_from(ctx, from, seq, len);
}
static bool be_ack(void *ctx, uint32_t seq) {
    return mr_chunkbuf_ack(ctx, seq);
}
static void be_mute(void *ctx, bool muted) {
    (void)ctx;
    s_status.state = muted ? MR_STATE_MUTED : MR_STATE_RECORDING;
}
static bool be_busy(void *ctx) {
    (void)ctx;
    return false;  // transfers are sent at once here
}
static size_t read_buf(void *ctx, uint32_t seq, size_t off, uint8_t *dst, size_t n) {
    return mr_chunkbuf_read(ctx, seq, off, dst, n);
}

static void cmd_record(char *args) {
    char *end;
    uint32_t n_samples = (uint32_t)strtoul(args, &end, 10);
    static uint8_t payload[MAX_PAYLOAD];
    size_t len = parse_hex(end + 1, payload, sizeof payload);
    if (s_status.state != MR_STATE_RECORDING) {
        printf("none\n");
        return;
    }
    mr_chunk_header_t h = {.boot_id = s_status.boot_id,
                           .seq = s_next_seq++,
                           .start_uptime_ms = s_status.uptime_ms,
                           .n_samples = n_samples,
                           .payload_len = (uint32_t)len,
                           .codec = MR_CODEC_IMA_ADPCM_256,
                           .flags = s_gap ? MR_CHUNK_FLAG_GAP_BEFORE : 0,
                           .sample_rate = 16000,
                           .crc32 = mr_crc32(0, payload, len)};
    s_gap = false;
    s_status.uptime_ms += (uint64_t)n_samples * 1000 / 16000;
    mr_chunkbuf_put(&s_buf, &h, payload);
    uint8_t raw[MR_CHUNK_HEADER_SIZE];
    mr_chunk_header_pack(&h, raw);
    print_hex("chunk", raw, sizeof raw);
}

static void cmd_write(char *args, uint16_t mtu) {
    uint8_t req[64], resp[MR_RESPONSE_MAX];
    size_t len = parse_hex(args, req, sizeof req);
    mr_proto_backend_t be = {be_find, be_ack, be_mute, be_busy, &s_buf, mtu};
    mr_proto_action_t act;
    size_t r = mr_proto_handle_request(req, len, &be, resp, &act);
    print_hex("control", resp, r);
    if (act.kind == MR_PROTO_ACT_TRANSFER) {
        static uint8_t frame[MR_FRAME_HEADER_SIZE + 512];
        for (uint32_t i = 0; i < act.n_frames; i++) {
            size_t n = mr_proto_build_frame(frame, act.seq, (uint16_t)i, act.frame_capacity, read_buf, &s_buf);
            print_hex("data", frame, n);
        }
    } else if (act.kind == MR_PROTO_ACT_SLEEP) {
        s_status.state = MR_STATE_GOING_TO_SLEEP;
        printf("sleep %u\n", act.sleep_s);
    }
}

int main(int argc, char **argv) {
    if (argc < 3) {
        fprintf(stderr, "usage: pin_sim CAPACITY_CHUNKS MTU\n");
        return 2;
    }
    uint16_t capacity = (uint16_t)atoi(argv[1]);
    uint16_t mtu = (uint16_t)atoi(argv[2]);
    size_t slot = mr_chunkbuf_slot_size(MAX_PAYLOAD);
    uint8_t *mem = malloc((size_t)capacity * slot + 1);
    mr_chunkbuf_slot_t *slots = calloc(capacity + 1, sizeof *slots);
    if (!mem || !slots) {
        return 1;
    }
    mr_chunkbuf_init(&s_buf, mem, slot, slots, capacity);

    char *line = NULL;
    size_t cap = 0;
    ssize_t got;
    while ((got = getline(&line, &cap, stdin)) > 0) {
        line[strcspn(line, "\r\n")] = '\0';
        char *args = strchr(line, ' ');
        args = args ? args + 1 : line + strlen(line);
        if (strncmp(line, "record ", 7) == 0) {
            cmd_record(args);
        } else if (strcmp(line, "overflow") == 0) {
            s_gap = true;
        } else if (strncmp(line, "write", 5) == 0) {
            cmd_write(args, mtu);
        } else if (strcmp(line, "status") == 0) {
            uint8_t raw[MR_STATUS_SIZE];
            mr_chunkbuf_get_status(&s_buf, &s_status.buffer);
            mr_proto_status_pack(&s_status, raw);
            print_hex("status", raw, sizeof raw);
        } else {
            printf("error unknown command\n");
        }
        printf("end\n");
        fflush(stdout);
    }
    free(line);
    free(mem);
    free(slots);
    return 0;
}
