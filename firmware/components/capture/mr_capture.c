#include "mr_capture.h"

#include <inttypes.h>
#include <stdatomic.h>
#include <stdbool.h>

#include "driver/i2s_pdm.h"
#include "esp_check.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "mr_chunker.h"
#include "mr_chunkstore.h"
#include "mr_dsp.h"
#include "mr_pcm_ring.h"
#include "sdkconfig.h"

static const char *TAG = "capture";

#define READ_SAMPLES (MR_CAPTURE_RATE_HZ / 50)  // 20 ms
#define RING_SAMPLES ((size_t)CONFIG_MR_DUMP_RING_S * MR_CAPTURE_RATE_HZ)

static i2s_chan_handle_t s_rx;
static atomic_uint s_overflows;
static atomic_int s_gain_db = CONFIG_MR_MIC_GAIN_DB;
static atomic_int s_gain_q8;

static SemaphoreHandle_t s_ring_lock;
static mr_pcm_ring_t s_ring;
static bool s_frozen;
static size_t s_frozen_window;
static int64_t s_frozen_until_us;

static mr_chunker_t s_chunker;
static atomic_bool s_muted;
static mr_capture_chunk_listener_t s_listener;

void mr_capture_set_muted(bool muted) {
    atomic_store(&s_muted, muted);
}

void mr_capture_set_chunk_listener(mr_capture_chunk_listener_t listener) {
    s_listener = listener;
}

static bool IRAM_ATTR on_overflow(i2s_chan_handle_t handle, i2s_event_data_t *event, void *ctx) {
    atomic_fetch_add(&s_overflows, 1);
    return false;
}

void mr_capture_set_gain_db(int db) {
    atomic_store(&s_gain_db, db);
    atomic_store(&s_gain_q8, mr_gain_q8_from_db((float)db));
}

int mr_capture_gain_db(void) {
    return atomic_load(&s_gain_db);
}

static int64_t hold_deadline(void) {
    return esp_timer_get_time() + (int64_t)CONFIG_MR_DUMP_HOLD_S * 1000000;
}

size_t mr_capture_freeze(size_t want_samples) {
    xSemaphoreTake(s_ring_lock, portMAX_DELAY);
    s_frozen = true;
    s_frozen_window = want_samples < s_ring.count ? want_samples : s_ring.count;
    s_frozen_until_us = hold_deadline();
    size_t window = s_frozen_window;
    xSemaphoreGive(s_ring_lock);
    return window;
}

size_t mr_capture_read_frozen(size_t offset, int16_t *dst, size_t n) {
    size_t got = 0;
    xSemaphoreTake(s_ring_lock, portMAX_DELAY);
    if (s_frozen) {
        s_frozen_until_us = hold_deadline();
        got = mr_pcm_ring_copy_recent(&s_ring, s_frozen_window, offset, dst, n);
    }
    xSemaphoreGive(s_ring_lock);
    return got;
}

void mr_capture_resume(void) {
    xSemaphoreTake(s_ring_lock, portMAX_DELAY);
    s_frozen = false;
    xSemaphoreGive(s_ring_lock);
}

// Stores a block unless a dump holds the ring; returns true if the hold just expired.
static bool store(const int16_t *pcm, size_t n) {
    bool expired = false;
    xSemaphoreTake(s_ring_lock, portMAX_DELAY);
    if (s_frozen && esp_timer_get_time() > s_frozen_until_us) {
        s_frozen = false;
        expired = true;
    }
    if (!s_frozen && s_ring.cap > 0) {
        mr_pcm_ring_write(&s_ring, pcm, n);
    }
    xSemaphoreGive(s_ring_lock);
    return expired;
}

static void on_chunk(const mr_chunk_header_t *h, const uint8_t *payload, void *ctx) {
    bool was_empty = false;
    mr_chunkbuf_put_result_t r = mr_chunkstore_put(h, payload, &was_empty);
    if (s_listener && r != MR_CHUNKBUF_TOO_BIG) {
        s_listener(was_empty);
    }
    mr_chunkbuf_status_t st;
    mr_chunkstore_status(&st);
    ESP_LOGI(TAG,
             "chunk %" PRIu32 ": %" PRIu32 " samples from %" PRIu64 " ms, %" PRIu32 " bytes, crc %08" PRIx32
             "%s; buffer %u/%u, dropped %" PRIu32 "%s",
             h->seq, h->n_samples, h->start_uptime_ms, h->payload_len, h->crc32,
             (h->flags & MR_CHUNK_FLAG_GAP_BEFORE) ? ", GAP_BEFORE" : "", st.ready_chunks, st.capacity_chunks,
             st.dropped_chunks,
             r == MR_CHUNKBUF_TOO_BIG                 ? " (NOT STORED)"
             : r == MR_CHUNKBUF_STORED_DROPPED_OLDEST ? " (buffer full: oldest dropped)"
                                                      : "");
}

static void capture_task(void *arg) {
    static int16_t pcm[READ_SAMPLES];
    mr_hpf_t hpf;
    mr_hpf_init(&hpf, CONFIG_MR_MIC_HPF_HZ, MR_CAPTURE_RATE_HZ);
    mr_level_t level;
    mr_level_reset(&level);
    size_t clipped = 0;
    unsigned last_overflows = 0;
    int64_t next_log = esp_timer_get_time() + (int64_t)CONFIG_MR_STATS_PERIOD_S * 1000000;
    // Sample clock for chunk timestamps: uptime of an anchor sample + samples counted since. It does not drift
    // (the I2S clock and esp_timer share the crystal) and is re-anchored when an overflow loses audio.
    bool anchored = false;
    unsigned anchor_overflows = 0;
    int64_t anchor_us = 0;
    uint64_t since_anchor = 0;

    for (;;) {
        if (atomic_load(&s_muted)) {
            mr_chunker_flush(&s_chunker);  // the chunk in progress is closed
            i2s_channel_disable(s_rx);     // microphone clock off
            ESP_LOGI(TAG, "muted");
            while (atomic_load(&s_muted)) {
                vTaskDelay(pdMS_TO_TICKS(100));
            }
            ESP_ERROR_CHECK(i2s_channel_enable(s_rx));
            ESP_LOGI(TAG, "recording again");
            anchored = false;  // new timeline; muting is not a gap, so no GAP_BEFORE
            anchor_overflows = atomic_load(&s_overflows);
            mr_level_reset(&level);
            next_log = esp_timer_get_time() + (int64_t)CONFIG_MR_STATS_PERIOD_S * 1000000;
        }
        size_t bytes = 0;
        esp_err_t err = i2s_channel_read(s_rx, pcm, sizeof pcm, &bytes, pdMS_TO_TICKS(200));
        if (err != ESP_OK) {
            ESP_LOGW(TAG, "i2s read: %s", esp_err_to_name(err));
            continue;
        }
        size_t n = bytes / sizeof(int16_t);
        unsigned overflows_now = atomic_load(&s_overflows);
        bool gap = anchored && overflows_now != anchor_overflows;
        if (!anchored || gap) {
            // these samples were read just now; they started n samples ago (more if DMA buffers were queued)
            anchor_us = esp_timer_get_time() - (int64_t)n * 1000000 / MR_CAPTURE_RATE_HZ;
            since_anchor = 0;
            anchor_overflows = overflows_now;
            anchored = true;
        }
        uint64_t first_ms = (uint64_t)(anchor_us + (int64_t)(since_anchor * 1000000 / MR_CAPTURE_RATE_HZ)) / 1000;
        since_anchor += n;
        mr_hpf_process(&hpf, pcm, n);
        clipped += mr_gain_apply(pcm, n, atomic_load(&s_gain_q8));
        mr_level_add(&level, pcm, n);
        mr_chunker_push(&s_chunker, pcm, n, first_ms, gap);
        if (store(pcm, n)) {
            esp_log_level_set("*", CONFIG_LOG_DEFAULT_LEVEL);  // the dump muted the logs
            ESP_LOGW(TAG, "dump hold expired, recording to the ring again");
        }

        int64_t now = esp_timer_get_time();
        if (now >= next_log) {
            next_log += (int64_t)CONFIG_MR_STATS_PERIOD_S * 1000000;
            unsigned overflows = atomic_load(&s_overflows);
            ESP_LOGI(TAG,
                     "rms %.1f dBFS  peak %.1f dBFS  clipped %u  overflows %u (+%u)  gain %d dB  heap %u  psram %u",
                     mr_level_rms_dbfs(&level), mr_level_peak_dbfs(&level), (unsigned)clipped, overflows,
                     overflows - last_overflows, mr_capture_gain_db(),
                     (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
                     (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
            if (level.n > 0 && level.peak == 0) {
                ESP_LOGW(TAG, "all samples are zero: try the other PDM slot (menuconfig, MR_MIC_SLOT)");
            }
            last_overflows = overflows;
            clipped = 0;
            mr_level_reset(&level);
        }
    }
}

esp_err_t mr_capture_start(uint32_t boot_id) {
    int16_t *ring = RING_SAMPLES ? heap_caps_malloc(RING_SAMPLES * sizeof(int16_t), MALLOC_CAP_SPIRAM) : NULL;
    uint8_t *payload = heap_caps_malloc((size_t)CONFIG_MR_CHUNK_BLOCKS * IMA_ADPCM_BLOCK_BYTES, MALLOC_CAP_SPIRAM);
    s_ring_lock = xSemaphoreCreateMutex();
    if ((RING_SAMPLES && !ring) || !payload || !s_ring_lock) {
        ESP_LOGE(TAG, "no memory for the %d s ring or the chunk payload", CONFIG_MR_DUMP_RING_S);
        return ESP_ERR_NO_MEM;
    }
    mr_pcm_ring_init(&s_ring, ring, RING_SAMPLES);
    // the chunk buffer takes the PSRAM left after the ring and the chunker
    ESP_RETURN_ON_ERROR(mr_chunkstore_init((size_t)CONFIG_MR_CHUNK_BLOCKS * IMA_ADPCM_BLOCK_BYTES,
                                           (size_t)CONFIG_MR_CHUNK_PSRAM_RESERVE_KB * 1024),
                        TAG, "chunk buffer");
    mr_chunker_init(&s_chunker, boot_id, MR_CAPTURE_RATE_HZ, payload, CONFIG_MR_CHUNK_BLOCKS, on_chunk, NULL);
    mr_capture_set_gain_db(CONFIG_MR_MIC_GAIN_DB);

    i2s_chan_config_t chan = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);  // only I2S0 converts PDM
    chan.dma_desc_num = 8;
    chan.dma_frame_num = READ_SAMPLES;  // 8 x 20 ms of DMA buffering
    ESP_RETURN_ON_ERROR(i2s_new_channel(&chan, NULL, &s_rx), TAG, "i2s_new_channel");

    i2s_pdm_rx_config_t cfg = {
        .clk_cfg = I2S_PDM_RX_CLK_DEFAULT_CONFIG(MR_CAPTURE_RATE_HZ),
        .slot_cfg = I2S_PDM_RX_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO),
        .gpio_cfg = {.clk = CONFIG_MR_MIC_CLK_GPIO, .din = CONFIG_MR_MIC_DATA_GPIO},
    };
#ifdef CONFIG_MR_MIC_SLOT_RIGHT
    cfg.slot_cfg.slot_mask = I2S_PDM_SLOT_RIGHT;
#endif
    ESP_RETURN_ON_ERROR(i2s_channel_init_pdm_rx_mode(s_rx, &cfg), TAG, "pdm rx mode");
    i2s_event_callbacks_t cbs = {.on_recv_q_ovf = on_overflow};
    ESP_RETURN_ON_ERROR(i2s_channel_register_event_callback(s_rx, &cbs, NULL), TAG, "callbacks");
    ESP_RETURN_ON_ERROR(i2s_channel_enable(s_rx), TAG, "enable");

    BaseType_t ok = xTaskCreatePinnedToCore(capture_task, "capture", 4096, NULL, 10, NULL, 1);
    if (ok != pdPASS) {
        return ESP_ERR_NO_MEM;
    }
    ESP_LOGI(TAG, "PDM mic CLK %d DATA %d, %d Hz, high-pass %d Hz, gain %d dB, ring %d s in PSRAM",
             CONFIG_MR_MIC_CLK_GPIO, CONFIG_MR_MIC_DATA_GPIO, MR_CAPTURE_RATE_HZ, CONFIG_MR_MIC_HPF_HZ,
             CONFIG_MR_MIC_GAIN_DB, CONFIG_MR_DUMP_RING_S);
    ESP_LOGI(TAG, "chunks: boot_id %08" PRIx32 ", %d ADPCM blocks (%d samples, %d bytes)", boot_id,
             CONFIG_MR_CHUNK_BLOCKS, CONFIG_MR_CHUNK_BLOCKS * IMA_ADPCM_BLOCK_SAMPLES,
             CONFIG_MR_CHUNK_BLOCKS * IMA_ADPCM_BLOCK_BYTES);
    return ESP_OK;
}
