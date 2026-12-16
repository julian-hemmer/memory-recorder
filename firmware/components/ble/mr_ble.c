#include "mr_ble.h"

#include <inttypes.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

#include "esp_app_desc.h"
#include "esp_log.h"
#include "esp_sleep.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "host/ble_hs.h"
#include "host/ble_store.h"
#include "host/util/util.h"
#include "mr_capture.h"
#include "mr_chunkstore.h"
#include "mr_pairing.h"
#include "mr_proto.h"
#include "nimble/nimble_port.h"
#include "nimble/nimble_port_freertos.h"
#include "nvs_flash.h"
#include "sdkconfig.h"
#include "services/gap/ble_svc_gap.h"
#include "services/gatt/ble_svc_gatt.h"
#include "store/config/ble_store_config.h"

#ifdef CONFIG_BT_NIMBLE_SM_LEGACY
#error "legacy pairing must be off: delete sdkconfig, then run idf.py set-target esp32s3"
#endif

void ble_store_config_init(void);  // not in the header; declared like the ESP-IDF examples do

static const char *TAG = "ble";

static const ble_uuid128_t SERVICE_UUID = BLE_UUID128_INIT(MR_UUID128(MR_UUID_SERVICE));
static const ble_uuid128_t CONTROL_UUID = BLE_UUID128_INIT(MR_UUID128(MR_UUID_CONTROL));
static const ble_uuid128_t DATA_UUID = BLE_UUID128_INIT(MR_UUID128(MR_UUID_DATA));
static const ble_uuid128_t STATUS_UUID = BLE_UUID128_INIT(MR_UUID128(MR_UUID_STATUS));

// Fast advertising after boot or disconnect, then slow (docs/protocol/ble.md, "Advertising").
#define ADV_FAST_ITVL_MS 100
#define ADV_FAST_DURATION_MS 30000
#define ADV_SLOW_ITVL_MS 1000

#define STATUS_PERIOD_MS 60000
#define INDICATION_TIMEOUT_MS 5000
#define NOTIFY_RETRY_MS 2

#ifdef CONFIG_MR_BLE_REQUIRE_ENCRYPTION
#define REQUIRE_ENCRYPTION true
#define ENC_READ BLE_GATT_CHR_F_READ_ENC
#define ENC_WRITE BLE_GATT_CHR_F_WRITE_ENC
#define ENC_SUBSCRIBE BLE_GATT_CHR_F_NOTIFY_INDICATE_ENC  // the CCCD write (subscribing) needs encryption too
#else
#define REQUIRE_ENCRYPTION false
#define ENC_READ 0
#define ENC_WRITE 0
#define ENC_SUBSCRIBE 0
#endif

static uint8_t s_own_addr_type;
static char s_name[16];
static uint16_t s_control_handle, s_data_handle, s_status_handle;

// Connection state, written by the NimBLE host task, read by the TX task.
static atomic_uint s_conn = BLE_HS_CONN_HANDLE_NONE;
static atomic_bool s_sub_control, s_sub_data, s_sub_status;
static atomic_bool s_transfer_busy;
static atomic_uint s_state = MR_STATE_RECORDING;
static uint32_t s_boot_id;
static uint8_t s_fw_version[3];

static mr_pairing_window_t s_window;
static portMUX_TYPE s_window_lock = portMUX_INITIALIZER_UNLOCKED;
static bool s_peer_was_bonded;  // at connection time (host task only)

// Everything the pin sends goes through one TX task, in order: a response is indicated and confirmed before the
// Data frames of its GET, and before the next response (ATT allows one outstanding indication).
typedef enum { JOB_RESPONSE, JOB_STATUS } job_kind_t;
typedef struct {
    job_kind_t kind;
    uint8_t len;
    uint8_t resp[MR_RESPONSE_MAX];
    mr_proto_action_t act;
} job_t;
static QueueHandle_t s_jobs;
static SemaphoreHandle_t s_indicated;  // given by NOTIFY_TX when the indication is confirmed or failed
static atomic_bool s_indication_ok;

static void advertise(bool fast);

// ---------------------------------------------------------------------------------------------------------------
// Status

static void current_status(mr_status_t *st) {
    *st = (mr_status_t){
        .state = (uint8_t)atomic_load(&s_state),
        .boot_id = s_boot_id,
        .uptime_ms = (uint64_t)esp_timer_get_time() / 1000,
    };
    mr_chunkstore_status(&st->buffer);
    memcpy(st->firmware_version, s_fw_version, 3);
}

static void queue_status(void) {
    job_t job = {.kind = JOB_STATUS};
    xQueueSend(s_jobs, &job, 0);  // a full queue already holds work that will be followed by fresh Status
}

void mr_ble_set_boot_id(uint32_t boot_id) {
    s_boot_id = boot_id;
}

void mr_ble_chunk_stored(bool buffer_was_empty) {
    if (buffer_was_empty) {
        queue_status();
    }
}

// ---------------------------------------------------------------------------------------------------------------
// Control requests (NimBLE host task)

static bool be_find(void *ctx, uint32_t from, uint32_t *seq, uint32_t *len) {
    return mr_chunkstore_find_from(from, seq, len);
}

static bool be_ack(void *ctx, uint32_t seq) {
    return mr_chunkstore_ack(seq);
}

static void be_set_muted(void *ctx, bool muted) {
    unsigned before = atomic_exchange(&s_state, muted ? MR_STATE_MUTED : MR_STATE_RECORDING);
    mr_capture_set_muted(muted);
    if (before != atomic_load(&s_state)) {
        ESP_LOGI(TAG, "%s", muted ? "muted" : "recording");
        queue_status();
    }
}

static bool be_busy(void *ctx) {
    return atomic_load(&s_transfer_busy);
}

static int control_write(uint16_t conn, struct ble_gatt_access_ctxt *ctxt) {
    uint8_t req[32];
    uint16_t len = OS_MBUF_PKTLEN(ctxt->om);
    if (len > sizeof req) {
        len = sizeof req;  // longer than any request: the handler answers BAD_REQUEST on the wrong length
    }
    ble_hs_mbuf_to_flat(ctxt->om, req, len, NULL);

    mr_proto_backend_t be = {be_find, be_ack, be_set_muted, be_busy, NULL, ble_att_mtu(conn)};
    job_t job = {.kind = JOB_RESPONSE};
    job.len = (uint8_t)mr_proto_handle_request(req, len, &be, job.resp, &job.act);
    if (job.act.kind == MR_PROTO_ACT_TRANSFER) {
        atomic_store(&s_transfer_busy, true);  // until the TX task has sent the frames
    } else if (job.act.kind == MR_PROTO_ACT_SLEEP) {
        atomic_store(&s_state, MR_STATE_GOING_TO_SLEEP);
    }
    if (xQueueSend(s_jobs, &job, 0) != pdTRUE) {
        atomic_store(&s_transfer_busy, false);
        ESP_LOGW(TAG, "request 0x%02x dropped: TX queue full", req[0]);
    }
    return 0;
}

static int access_cb(uint16_t conn, uint16_t attr, struct ble_gatt_access_ctxt *ctxt, void *arg) {
    if (attr == s_control_handle && ctxt->op == BLE_GATT_ACCESS_OP_WRITE_CHR) {
        return control_write(conn, ctxt);
    }
    if (attr == s_status_handle && ctxt->op == BLE_GATT_ACCESS_OP_READ_CHR) {
        mr_status_t st;
        uint8_t raw[MR_STATUS_SIZE];
        current_status(&st);
        mr_proto_status_pack(&st, raw);
        return os_mbuf_append(ctxt->om, raw, sizeof raw) == 0 ? 0 : BLE_ATT_ERR_INSUFFICIENT_RES;
    }
    return BLE_ATT_ERR_UNLIKELY;
}

static const struct ble_gatt_svc_def SERVICES[] = {
    {
        .type = BLE_GATT_SVC_TYPE_PRIMARY,
        .uuid = &SERVICE_UUID.u,
        .characteristics =
            (struct ble_gatt_chr_def[]){
                {.uuid = &CONTROL_UUID.u,
                 .access_cb = access_cb,
                 .flags = BLE_GATT_CHR_F_WRITE | BLE_GATT_CHR_F_INDICATE | ENC_WRITE | ENC_SUBSCRIBE,
                 .val_handle = &s_control_handle},
                {.uuid = &DATA_UUID.u,
                 .access_cb = access_cb,
                 .flags = BLE_GATT_CHR_F_NOTIFY | ENC_SUBSCRIBE,
                 .val_handle = &s_data_handle},
                {.uuid = &STATUS_UUID.u,
                 .access_cb = access_cb,
                 .flags = BLE_GATT_CHR_F_READ | BLE_GATT_CHR_F_NOTIFY | ENC_READ | ENC_SUBSCRIBE,
                 .val_handle = &s_status_handle},
                {0},
            },
    },
    {0},
};

// ---------------------------------------------------------------------------------------------------------------
// TX task

static bool connected(uint16_t conn) {
    return atomic_load(&s_conn) == conn && conn != BLE_HS_CONN_HANDLE_NONE;
}

// Notifies, waiting while NimBLE is out of buffers. Returns false when the link is gone or the stack refuses.
static bool notify(uint16_t conn, uint16_t handle, const uint8_t *data, size_t len) {
    while (connected(conn)) {
        struct os_mbuf *om = ble_hs_mbuf_from_flat(data, (uint16_t)len);
        if (!om) {
            vTaskDelay(pdMS_TO_TICKS(NOTIFY_RETRY_MS));
            continue;
        }
        int rc = ble_gatts_notify_custom(conn, handle, om);  // consumes om
        if (rc == 0) {
            return true;
        }
        if (rc != BLE_HS_ENOMEM && rc != BLE_HS_EBUSY) {
            ESP_LOGW(TAG, "notify rc=%d", rc);
            return false;
        }
        vTaskDelay(pdMS_TO_TICKS(NOTIFY_RETRY_MS));
    }
    return false;
}

static bool indicate(uint16_t conn, const uint8_t *data, size_t len) {
    struct os_mbuf *om = ble_hs_mbuf_from_flat(data, (uint16_t)len);
    if (!om || !atomic_load(&s_sub_control)) {
        os_mbuf_free_chain(om);
        return false;
    }
    xSemaphoreTake(s_indicated, 0);  // drop a stale confirmation
    if (ble_gatts_indicate_custom(conn, s_control_handle, om) != 0) {
        return false;
    }
    return xSemaphoreTake(s_indicated, pdMS_TO_TICKS(INDICATION_TIMEOUT_MS)) == pdTRUE && atomic_load(&s_indication_ok);
}

static size_t read_store(void *ctx, uint32_t seq, size_t off, uint8_t *dst, size_t n) {
    return mr_chunkstore_read(seq, off, dst, n);
}

static void send_chunk(uint16_t conn, const mr_proto_action_t *act) {
    static uint8_t frame[MR_FRAME_HEADER_SIZE + 512];
    int64_t t0 = esp_timer_get_time();
    uint32_t sent = 0;
    for (; sent < act->n_frames && atomic_load(&s_sub_data); sent++) {
        size_t n = mr_proto_build_frame(frame, act->seq, (uint16_t)sent, act->frame_capacity, read_store, NULL);
        if (n == 0) {
            ESP_LOGW(TAG, "chunk %" PRIu32 " left the buffer during its transfer", act->seq);
            break;
        }
        if (!notify(conn, s_data_handle, frame, n)) {
            break;
        }
    }
    int64_t ms = (esp_timer_get_time() - t0) / 1000;
    ESP_LOGI(TAG, "chunk %" PRIu32 ": %" PRIu32 "/%" PRIu32 " frames in %d ms", act->seq, sent, act->n_frames, (int)ms);
}

static void send_status(uint16_t conn) {
    if (!atomic_load(&s_sub_status)) {
        return;
    }
    mr_status_t st;
    uint8_t raw[MR_STATUS_SIZE];
    current_status(&st);
    mr_proto_status_pack(&st, raw);
    notify(conn, s_status_handle, raw, sizeof raw);
}

static void go_to_sleep(uint16_t conn, uint32_t seconds) {
    send_status(conn);  // state = going to sleep
    vTaskDelay(pdMS_TO_TICKS(200));
    ESP_LOGW(TAG, "deep sleep for %" PRIu32 " s: the chunk buffer is lost", seconds);
    if (connected(conn)) {
        ble_gap_terminate(conn, BLE_ERR_REM_USER_CONN_TERM);
        vTaskDelay(pdMS_TO_TICKS(200));
    }
    esp_sleep_enable_timer_wakeup((uint64_t)seconds * 1000000);
    esp_deep_sleep_start();
}

static void tx_task(void *arg) {
    int64_t last_status_us = 0;
    for (;;) {
        job_t job;
        bool got = xQueueReceive(s_jobs, &job, pdMS_TO_TICKS(1000)) == pdTRUE;
        uint16_t conn = (uint16_t)atomic_load(&s_conn);
        int64_t now = esp_timer_get_time();
        if (!got) {
            if (conn != BLE_HS_CONN_HANDLE_NONE && now - last_status_us >= (int64_t)STATUS_PERIOD_MS * 1000) {
                send_status(conn);
                last_status_us = now;
            }
            continue;
        }
        if (job.kind == JOB_STATUS) {
            if (conn != BLE_HS_CONN_HANDLE_NONE) {
                send_status(conn);
                last_status_us = now;
            }
            continue;
        }
        bool confirmed = conn != BLE_HS_CONN_HANDLE_NONE && indicate(conn, job.resp, job.len);
        if (job.act.kind == MR_PROTO_ACT_TRANSFER) {
            if (confirmed) {
                send_chunk(conn, &job.act);
            }
            atomic_store(&s_transfer_busy, false);
        } else if (job.act.kind == MR_PROTO_ACT_SLEEP) {
            go_to_sleep(conn, job.act.sleep_s);
        }
    }
}

// ---------------------------------------------------------------------------------------------------------------
// Pairing and bonds

static uint64_t uptime_ms(void) {
    return (uint64_t)esp_timer_get_time() / 1000;
}

static bool window_open(void) {
    taskENTER_CRITICAL(&s_window_lock);
    bool open = mr_pairing_window_is_open(&s_window, uptime_ms());
    taskEXIT_CRITICAL(&s_window_lock);
    return open;
}

void mr_ble_open_pairing_window(void) {
    taskENTER_CRITICAL(&s_window_lock);
    mr_pairing_window_open(&s_window, uptime_ms(), CONFIG_MR_BLE_PAIRING_WINDOW_S * 1000u);
    taskEXIT_CRITICAL(&s_window_lock);
    ESP_LOGI(TAG, "pairing window open for %d s", CONFIG_MR_BLE_PAIRING_WINDOW_S);
}

uint32_t mr_ble_pairing_window_left_s(void) {
    taskENTER_CRITICAL(&s_window_lock);
    uint32_t left = mr_pairing_window_left_s(&s_window, uptime_ms());
    taskEXIT_CRITICAL(&s_window_lock);
    return left;
}

static void close_window(void) {
    taskENTER_CRITICAL(&s_window_lock);
    mr_pairing_window_close(&s_window);
    taskEXIT_CRITICAL(&s_window_lock);
}

static bool peer_bonded(const ble_addr_t *addr) {
    struct ble_store_key_sec key = {.peer_addr = *addr};
    struct ble_store_value_sec value;
    return ble_store_read_peer_sec(&key, &value) == 0;
}

static void format_addr(char *out, size_t size, const ble_addr_t *a) {
    snprintf(out, size, "%02X:%02X:%02X:%02X:%02X:%02X", a->val[5], a->val[4], a->val[3], a->val[2], a->val[1],
             a->val[0]);
}

int mr_ble_bonded_peers(uint8_t (*addrs)[6], int max) {
    ble_addr_t peers[MYNEWT_VAL(BLE_STORE_MAX_BONDS)];
    int n = 0;
    if (ble_store_util_bonded_peers(peers, &n, MYNEWT_VAL(BLE_STORE_MAX_BONDS)) != 0) {
        return 0;
    }
    for (int i = 0; i < n && i < max; i++) {
        memcpy(addrs[i], peers[i].val, 6);
    }
    return n;
}

esp_err_t mr_ble_clear_bonds(void) {
    int rc = ble_store_clear();
    uint16_t conn = (uint16_t)atomic_load(&s_conn);
    if (conn != BLE_HS_CONN_HANDLE_NONE) {
        ble_gap_terminate(conn, BLE_ERR_REM_USER_CONN_TERM);
    }
    ESP_LOGW(TAG, "all bonds cleared");
    return rc == 0 ? ESP_OK : ESP_FAIL;
}

// ---------------------------------------------------------------------------------------------------------------
// GAP

// Returns false when the central was refused (and is being disconnected).
static bool admit(uint16_t conn) {
    struct ble_gap_conn_desc desc;
    if (ble_gap_conn_find(conn, &desc) != 0) {
        return false;
    }
    char addr[18];
    format_addr(addr, sizeof addr, &desc.peer_id_addr);
    s_peer_was_bonded = peer_bonded(&desc.peer_id_addr);
    bool open = window_open();
    if (!mr_pairing_accept_connection(REQUIRE_ENCRYPTION, s_peer_was_bonded, open)) {
        ESP_LOGW(TAG, "%s is not bonded and the pairing window is closed: refused (type `pair` in the console)", addr);
        ble_gap_terminate(conn, BLE_ERR_AUTH_FAIL);
        return false;
    }
    ESP_LOGI(TAG, "%s connected (%s)", addr,
             s_peer_was_bonded ? "bonded" : (open ? "not bonded, pairing window open" : "not bonded"));
    if (REQUIRE_ENCRYPTION && s_peer_was_bonded) {
        ble_gap_security_initiate(conn);  // encrypt with the stored keys right away
    }
    return true;
}

static void on_connect(uint16_t conn) {
    if (!admit(conn)) {
        return;
    }
    atomic_store(&s_conn, conn);
    // faster link for the Data frames (docs/protocol/ble.md, "Connection parameters")
    int rc =
        ble_gap_set_prefered_le_phy(conn, BLE_GAP_LE_PHY_2M_MASK, BLE_GAP_LE_PHY_2M_MASK, BLE_GAP_LE_PHY_CODED_ANY);
    if (rc != 0) {
        ESP_LOGW(TAG, "2M PHY request rc=%d", rc);
    }
    rc = ble_gap_set_data_len(conn, 251, 2120);
    if (rc != 0) {
        ESP_LOGW(TAG, "data length request rc=%d", rc);
    }
}

static void on_disconnect(void) {
    atomic_store(&s_conn, BLE_HS_CONN_HANDLE_NONE);
    atomic_store(&s_sub_control, false);
    atomic_store(&s_sub_data, false);
    atomic_store(&s_sub_status, false);
    atomic_store(&s_indication_ok, false);
    xSemaphoreGive(s_indicated);  // unblock a TX task waiting for a confirmation
}

static int gap_event(struct ble_gap_event *event, void *arg) {
    switch (event->type) {
        case BLE_GAP_EVENT_CONNECT:
            ESP_LOGI(TAG, "connect status=%d", event->connect.status);
            if (event->connect.status == 0) {
                on_connect(event->connect.conn_handle);
            } else {
                advertise(true);
            }
            break;
        case BLE_GAP_EVENT_DISCONNECT:
            ESP_LOGI(TAG, "disconnect reason=0x%x", event->disconnect.reason);
            on_disconnect();
            advertise(true);
            break;
        case BLE_GAP_EVENT_ADV_COMPLETE:
            // the fast phase ended without a connection
            if (atomic_load(&s_conn) == BLE_HS_CONN_HANDLE_NONE) {
                advertise(false);
            }
            break;
        case BLE_GAP_EVENT_ENC_CHANGE: {
            struct ble_gap_conn_desc desc;
            if (event->enc_change.status != 0 || ble_gap_conn_find(event->enc_change.conn_handle, &desc) != 0) {
                ESP_LOGW(TAG, "encryption failed status=%d", event->enc_change.status);
                break;
            }
            if (desc.sec_state.bonded && !s_peer_was_bonded) {
                char addr[18];
                format_addr(addr, sizeof addr, &desc.peer_id_addr);
                ESP_LOGI(TAG, "bonded with %s; pairing window closed", addr);
                s_peer_was_bonded = true;
                close_window();
            } else {
                ESP_LOGI(TAG, "link encrypted (%s)", desc.sec_state.bonded ? "bonded" : "not bonded");
            }
            break;
        }
        case BLE_GAP_EVENT_REPEAT_PAIRING: {
            // a bonded central pairs again: it lost its keys, or someone pretends to be it
            struct ble_gap_conn_desc desc;
            if (!mr_pairing_allow_repeat(window_open()) ||
                ble_gap_conn_find(event->repeat_pairing.conn_handle, &desc) != 0) {
                ESP_LOGW(TAG, "repeated pairing refused: pairing window closed");
                return BLE_GAP_REPEAT_PAIRING_IGNORE;
            }
            ble_store_util_delete_peer(&desc.peer_id_addr);
            s_peer_was_bonded = false;
            ESP_LOGI(TAG, "repeated pairing: old bond deleted");
            return BLE_GAP_REPEAT_PAIRING_RETRY;
        }
        case BLE_GAP_EVENT_MTU:
            ESP_LOGI(TAG, "mtu=%d", event->mtu.value);
            break;
        case BLE_GAP_EVENT_PHY_UPDATE_COMPLETE:
            ESP_LOGI(TAG, "phy tx=%d rx=%d", event->phy_updated.tx_phy, event->phy_updated.rx_phy);
            break;
        case BLE_GAP_EVENT_SUBSCRIBE: {
            uint16_t h = event->subscribe.attr_handle;
            if (h == s_control_handle) {
                atomic_store(&s_sub_control, event->subscribe.cur_indicate);
            } else if (h == s_data_handle) {
                atomic_store(&s_sub_data, event->subscribe.cur_notify);
            } else if (h == s_status_handle) {
                atomic_store(&s_sub_status, event->subscribe.cur_notify);
                if (event->subscribe.cur_notify) {
                    queue_status();
                }
            }
            break;
        }
        case BLE_GAP_EVENT_NOTIFY_TX:
            if (event->notify_tx.indication && event->notify_tx.attr_handle == s_control_handle &&
                event->notify_tx.status != 0) {
                // 0 = sent; BLE_HS_EDONE = confirmed by the relay; anything else = failed or timed out
                atomic_store(&s_indication_ok, event->notify_tx.status == BLE_HS_EDONE);
                xSemaphoreGive(s_indicated);
            }
            break;
        default:
            break;
    }
    return 0;
}

static void advertise(bool fast) {
    struct ble_hs_adv_fields fields = {0};
    fields.flags = BLE_HS_ADV_F_DISC_GEN | BLE_HS_ADV_F_BREDR_UNSUP;
    fields.uuids128 = &SERVICE_UUID;
    fields.num_uuids128 = 1;
    fields.uuids128_is_complete = 1;
    int rc = ble_gap_adv_set_fields(&fields);
    if (rc != 0) {
        ESP_LOGE(TAG, "adv fields rc=%d", rc);
        return;
    }

    struct ble_hs_adv_fields rsp = {0};
    rsp.name = (const uint8_t *)s_name;
    rsp.name_len = strlen(s_name);
    rsp.name_is_complete = 1;
    rc = ble_gap_adv_rsp_set_fields(&rsp);
    if (rc != 0) {
        ESP_LOGE(TAG, "scan response rc=%d", rc);
        return;
    }

    struct ble_gap_adv_params params = {0};
    params.conn_mode = BLE_GAP_CONN_MODE_UND;
    params.disc_mode = BLE_GAP_DISC_MODE_GEN;
    uint16_t itvl = BLE_GAP_ADV_ITVL_MS(fast ? ADV_FAST_ITVL_MS : ADV_SLOW_ITVL_MS);
    params.itvl_min = itvl;
    params.itvl_max = itvl;
    int32_t duration = fast ? ADV_FAST_DURATION_MS : BLE_HS_FOREVER;
    rc = ble_gap_adv_start(s_own_addr_type, NULL, duration, &params, gap_event, NULL);
    if (rc != 0 && rc != BLE_HS_EALREADY) {
        ESP_LOGE(TAG, "adv start rc=%d", rc);
    }
}

static void on_sync(void) {
    ble_hs_util_ensure_addr(0);
    ble_hs_id_infer_auto(0, &s_own_addr_type);
    uint8_t addr[6] = {0};
    ble_hs_id_copy_addr(s_own_addr_type, addr, NULL);  // addr[0] is the least significant byte
    snprintf(s_name, sizeof s_name, "MemRec-%02X%02X", addr[1], addr[0]);
    ble_svc_gap_device_name_set(s_name);
    ESP_LOGI(TAG, "advertising as %s", s_name);
    advertise(true);
}

static void on_reset(int reason) {
    ESP_LOGW(TAG, "host reset reason=%d", reason);
}

static void host_task(void *param) {
    nimble_port_run();
    nimble_port_freertos_deinit();
}

esp_err_t mr_ble_start(void) {
    unsigned major = 0, minor = 0, patch = 0;
    sscanf(esp_app_get_description()->version, "%u.%u.%u", &major, &minor, &patch);
    s_fw_version[0] = (uint8_t)major;
    s_fw_version[1] = (uint8_t)minor;
    s_fw_version[2] = (uint8_t)patch;

    s_jobs = xQueueCreate(8, sizeof(job_t));
    s_indicated = xSemaphoreCreateBinary();
    if (!s_jobs || !s_indicated) {
        return ESP_ERR_NO_MEM;
    }

    esp_err_t err = nvs_flash_init();  // NimBLE stores bonds in NVS
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    if (err != ESP_OK) {
        return err;
    }
    err = nimble_port_init();
    if (err != ESP_OK) {
        return err;
    }
    ble_hs_cfg.sync_cb = on_sync;
    ble_hs_cfg.reset_cb = on_reset;
    // LE Secure Connections, Just Works (no display, no button), bonding; keys kept in NVS
    ble_hs_cfg.sm_io_cap = BLE_HS_IO_NO_INPUT_OUTPUT;
    ble_hs_cfg.sm_bonding = 1;
    ble_hs_cfg.sm_mitm = 0;
    ble_hs_cfg.sm_sc = 1;
    // Not sm_sc_only: NimBLE then also demands an authenticated (MITM) link to access a characteristic, which Just
    // Works never gives. Legacy pairing is refused because it is compiled out.
    ble_hs_cfg.sm_sc_only = 0;
    ble_hs_cfg.sm_our_key_dist = BLE_SM_PAIR_KEY_DIST_ENC | BLE_SM_PAIR_KEY_DIST_ID;
    ble_hs_cfg.sm_their_key_dist = BLE_SM_PAIR_KEY_DIST_ENC | BLE_SM_PAIR_KEY_DIST_ID;
    ble_hs_cfg.store_status_cb = ble_store_util_status_rr;
    ble_store_config_init();
    mr_ble_open_pairing_window();  // after power-on
    ble_svc_gap_init();
    ble_svc_gatt_init();
    int rc = ble_gatts_count_cfg(SERVICES);
    if (rc == 0) {
        rc = ble_gatts_add_svcs(SERVICES);
    }
    if (rc != 0) {
        ESP_LOGE(TAG, "GATT service rc=%d", rc);
        return ESP_FAIL;
    }
    if (xTaskCreatePinnedToCore(tx_task, "ble_tx", 4096, NULL, 5, NULL, 0) != pdPASS) {
        return ESP_ERR_NO_MEM;
    }
    nimble_port_freertos_init(host_task);
    return ESP_OK;
}
