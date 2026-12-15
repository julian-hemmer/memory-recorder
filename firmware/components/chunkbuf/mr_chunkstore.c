#include "mr_chunkstore.h"

#include <inttypes.h>

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"

static const char *TAG = "chunkbuf";

static mr_chunkbuf_t s_buf;  // capacity 0 until init: puts are refused, finds and reads come back empty
static SemaphoreHandle_t s_lock;

#define LOCKED(stmt)                           \
    do {                                       \
        xSemaphoreTake(s_lock, portMAX_DELAY); \
        stmt;                                  \
        xSemaphoreGive(s_lock);                \
    } while (0)

esp_err_t mr_chunkstore_init(size_t max_payload, size_t reserve_bytes) {
    size_t slot_size = mr_chunkbuf_slot_size(max_payload);
    size_t largest = heap_caps_get_largest_free_block(MALLOC_CAP_SPIRAM);
    size_t usable = largest > reserve_bytes ? largest - reserve_bytes : 0;
    uint16_t capacity = mr_chunkbuf_capacity_for(usable, slot_size);
    uint8_t *mem = capacity ? heap_caps_malloc((size_t)capacity * slot_size, MALLOC_CAP_SPIRAM) : NULL;
    mr_chunkbuf_slot_t *slots = capacity ? heap_caps_calloc(capacity, sizeof *slots, MALLOC_CAP_INTERNAL) : NULL;
    s_lock = xSemaphoreCreateMutex();
    if (!mem || !slots || !s_lock) {
        ESP_LOGE(TAG, "no room for a chunk buffer (largest PSRAM block %u bytes)", (unsigned)largest);
        heap_caps_free(mem);
        heap_caps_free(slots);
        return ESP_ERR_NO_MEM;
    }
    mr_chunkbuf_init(&s_buf, mem, slot_size, slots, capacity);
    // a full chunk is 317 blocks of 505 samples at 16 kHz
    ESP_LOGI(TAG, "%u chunks of %u bytes in PSRAM, about %.1f min of audio (reserve %u KB)", capacity,
             (unsigned)slot_size, capacity * (max_payload / 256 * 505) / 16000.0 / 60.0,
             (unsigned)(reserve_bytes / 1024));
    return ESP_OK;
}

mr_chunkbuf_put_result_t mr_chunkstore_put(const mr_chunk_header_t *h, const uint8_t *payload, bool *was_empty) {
    mr_chunkbuf_put_result_t r = MR_CHUNKBUF_TOO_BIG;
    if (!s_lock) {
        return r;
    }
    LOCKED({
        if (was_empty) {
            *was_empty = s_buf.count == 0;
        }
        r = mr_chunkbuf_put(&s_buf, h, payload);
    });
    return r;
}

bool mr_chunkstore_find_from(uint32_t from_seq, uint32_t *seq, uint32_t *stream_len) {
    bool found = false;
    if (s_lock) {
        LOCKED(found = mr_chunkbuf_find_from(&s_buf, from_seq, seq, stream_len));
    }
    return found;
}

size_t mr_chunkstore_read(uint32_t seq, size_t offset, uint8_t *dst, size_t n) {
    size_t got = 0;
    if (s_lock) {
        LOCKED(got = mr_chunkbuf_read(&s_buf, seq, offset, dst, n));
    }
    return got;
}

bool mr_chunkstore_ack(uint32_t seq) {
    bool found = false;
    if (s_lock) {
        LOCKED(found = mr_chunkbuf_ack(&s_buf, seq));
    }
    return found;
}

void mr_chunkstore_status(mr_chunkbuf_status_t *st) {
    if (!s_lock) {
        *st = (mr_chunkbuf_status_t){0};
        return;
    }
    LOCKED(mr_chunkbuf_get_status(&s_buf, st));
}
