// Pin side of docs/protocol/ble.md without the radio: Control requests and responses, Status, Data frames.
// Pure C, so its behaviour is tested on the host against the relay's reference (relay/tests/test_fake_pin.py runs
// the same scenarios on relay/src/relay/fake_pin.py and on this code, through firmware/test_host/pin_sim.c).
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "mr_chunkbuf.h"

#define MR_PROTOCOL_VERSION 1
#define MR_STATUS_SIZE 36
#define MR_FRAME_HEADER_SIZE 6  // u32 seq, u16 frame_index
#define MR_ATT_OVERHEAD 3
#define MR_MIN_MTU 64
#define MR_MAX_SLEEP_S 86400
#define MR_RESPONSE_BIT 0x80
#define MR_RESPONSE_MAX 10  // GET OK: opcode, status, u32 seq, u32 n_frames

enum { MR_OP_GET = 0x10, MR_OP_ACK = 0x11, MR_OP_MUTE = 0x20, MR_OP_SLEEP = 0x21 };
enum { MR_RES_OK = 0, MR_RES_NOT_FOUND = 1, MR_RES_BAD_REQUEST = 2, MR_RES_BUSY = 3 };
enum { MR_STATE_RECORDING = 0, MR_STATE_MUTED = 1, MR_STATE_GOING_TO_SLEEP = 2 };

typedef struct {
    uint8_t state;  // MR_STATE_*
    uint16_t battery_mv;
    uint32_t boot_id;
    uint64_t uptime_ms;
    mr_chunkbuf_status_t buffer;
    uint8_t firmware_version[3];
} mr_status_t;

void mr_proto_status_pack(const mr_status_t *st, uint8_t out[MR_STATUS_SIZE]);

// Chunk-stream bytes per Data notification for a negotiated ATT MTU; 0 below MR_MIN_MTU.
size_t mr_proto_frame_capacity(uint16_t mtu);
// Number of Data frames for a chunk stream of stream_len bytes (0 if capacity is 0 or it exceeds 65536 frames).
uint32_t mr_proto_n_frames(uint32_t stream_len, size_t capacity);

// Reads chunk-stream bytes (mr_chunkbuf_read or mr_chunkstore_read with a context).
typedef size_t (*mr_proto_read_fn)(void *ctx, uint32_t seq, size_t offset, uint8_t *dst, size_t n);

// Builds Data frame `index` of chunk `seq` into out (MR_FRAME_HEADER_SIZE + capacity bytes). Returns its length,
// or 0 when the chunk is no longer in the buffer.
size_t mr_proto_build_frame(uint8_t *out, uint32_t seq, uint16_t index, size_t capacity, mr_proto_read_fn read,
                            void *ctx);

// What the request handler needs from the pin.
typedef struct {
    bool (*find_from)(void *ctx, uint32_t from_seq, uint32_t *seq, uint32_t *stream_len);
    bool (*ack)(void *ctx, uint32_t seq);
    void (*set_muted)(void *ctx, bool muted);
    bool (*transfer_busy)(void *ctx);  // a GET transfer is still sending frames
    void *ctx;
    uint16_t mtu;  // negotiated ATT MTU of the connection
} mr_proto_backend_t;

typedef enum {
    MR_PROTO_ACT_NONE = 0,
    MR_PROTO_ACT_TRANSFER,  // send n_frames Data frames of chunk seq after the response
    MR_PROTO_ACT_SLEEP,     // deep sleep for sleep_s seconds after the response
} mr_proto_act_kind_t;

typedef struct {
    mr_proto_act_kind_t kind;
    uint32_t seq;
    uint32_t n_frames;
    size_t frame_capacity;
    uint32_t sleep_s;
} mr_proto_action_t;

// Handles one Control write: fills resp (MR_RESPONSE_MAX bytes) and returns its length; *act says what the pin must
// do once the response is sent. Every request gets exactly one response.
size_t mr_proto_handle_request(const uint8_t *req, size_t len, const mr_proto_backend_t *be, uint8_t *resp,
                               mr_proto_action_t *act);
