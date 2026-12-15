#include "mr_proto.h"

#include <string.h>

static void put_u16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

static void put_u32(uint8_t *p, uint32_t v) {
    put_u16(p, (uint16_t)v);
    put_u16(p + 2, (uint16_t)(v >> 16));
}

static uint32_t get_u32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

void mr_proto_status_pack(const mr_status_t *st, uint8_t out[MR_STATUS_SIZE]) {
    out[0] = MR_PROTOCOL_VERSION;
    out[1] = st->state;
    put_u16(out + 2, st->battery_mv);
    put_u32(out + 4, st->boot_id);
    put_u32(out + 8, (uint32_t)st->uptime_ms);
    put_u32(out + 12, (uint32_t)(st->uptime_ms >> 32));
    put_u32(out + 16, st->buffer.oldest_seq);
    put_u32(out + 20, st->buffer.newest_seq);
    put_u16(out + 24, st->buffer.ready_chunks);
    put_u16(out + 26, st->buffer.capacity_chunks);
    put_u32(out + 28, st->buffer.dropped_chunks);
    memcpy(out + 32, st->firmware_version, 3);
    out[35] = 0;
}

size_t mr_proto_frame_capacity(uint16_t mtu) {
    return mtu < MR_MIN_MTU ? 0 : (size_t)mtu - MR_ATT_OVERHEAD - MR_FRAME_HEADER_SIZE;
}

uint32_t mr_proto_n_frames(uint32_t stream_len, size_t capacity) {
    if (capacity == 0) {
        return 0;
    }
    size_t n = (stream_len + capacity - 1) / capacity;
    return n > 65536 ? 0 : (uint32_t)n;  // frame_index is a u16
}

size_t mr_proto_build_frame(uint8_t *out, uint32_t seq, uint16_t index, size_t capacity, mr_proto_read_fn read,
                            void *ctx) {
    size_t got = read(ctx, seq, (size_t)index * capacity, out + MR_FRAME_HEADER_SIZE, capacity);
    if (got == 0) {
        return 0;
    }
    put_u32(out, seq);
    put_u16(out + 4, index);
    return MR_FRAME_HEADER_SIZE + got;
}

static size_t respond(uint8_t *resp, uint8_t opcode, uint8_t result) {
    resp[0] = opcode | MR_RESPONSE_BIT;
    resp[1] = result;
    return 2;
}

size_t mr_proto_handle_request(const uint8_t *req, size_t len, const mr_proto_backend_t *be, uint8_t *resp,
                               mr_proto_action_t *act) {
    memset(act, 0, sizeof *act);
    if (len == 0) {
        return respond(resp, 0, MR_RES_BAD_REQUEST);
    }
    uint8_t op = req[0];
    const uint8_t *params = req + 1;
    size_t n = len - 1;

    switch (op) {
        case MR_OP_GET: {
            if (n != 4) {
                break;
            }
            if (be->transfer_busy(be->ctx)) {
                return respond(resp, op, MR_RES_BUSY);
            }
            uint32_t seq, stream_len;
            if (!be->find_from(be->ctx, get_u32(params), &seq, &stream_len)) {
                return respond(resp, op, MR_RES_NOT_FOUND);
            }
            size_t capacity = mr_proto_frame_capacity(be->mtu);
            uint32_t n_frames = mr_proto_n_frames(stream_len, capacity);
            if (n_frames == 0) {
                break;  // MTU below the protocol minimum
            }
            *act = (mr_proto_action_t){
                .kind = MR_PROTO_ACT_TRANSFER, .seq = seq, .n_frames = n_frames, .frame_capacity = capacity};
            size_t r = respond(resp, op, MR_RES_OK);
            put_u32(resp + r, seq);
            put_u32(resp + r + 4, n_frames);
            return r + 8;
        }
        case MR_OP_ACK:
            if (n != 4) {
                break;
            }
            return respond(resp, op, be->ack(be->ctx, get_u32(params)) ? MR_RES_OK : MR_RES_NOT_FOUND);
        case MR_OP_MUTE:
            if (n != 1) {
                break;
            }
            be->set_muted(be->ctx, params[0] != 0);
            return respond(resp, op, MR_RES_OK);
        case MR_OP_SLEEP: {
            uint32_t s = n == 4 ? get_u32(params) : 0;
            if (s < 1 || s > MR_MAX_SLEEP_S) {
                break;
            }
            *act = (mr_proto_action_t){.kind = MR_PROTO_ACT_SLEEP, .sleep_s = s};
            return respond(resp, op, MR_RES_OK);
        }
        default:
            break;
    }
    return respond(resp, op, MR_RES_BAD_REQUEST);
}
