#include "mr_ble.h"

#include <stdio.h>
#include <string.h>

#include "esp_log.h"
#include "host/ble_hs.h"
#include "host/util/util.h"
#include "nimble/nimble_port.h"
#include "nimble/nimble_port_freertos.h"
#include "nvs_flash.h"
#include "services/gap/ble_svc_gap.h"

static const char *TAG = "ble";

static const ble_uuid128_t SERVICE_UUID = BLE_UUID128_INIT(MR_UUID128(MR_UUID_SERVICE));

// Fast advertising after boot or disconnect, then slow (docs/protocol/ble.md, "Advertising").
#define ADV_FAST_ITVL_MS 100
#define ADV_FAST_DURATION_MS 30000
#define ADV_SLOW_ITVL_MS 1000

static uint8_t s_own_addr_type;
static char s_name[16];

static void advertise(bool fast);

static int gap_event(struct ble_gap_event *event, void *arg) {
    switch (event->type) {
        case BLE_GAP_EVENT_CONNECT:
            ESP_LOGI(TAG, "connect status=%d", event->connect.status);
            if (event->connect.status != 0) {
                advertise(true);
            }
            break;
        case BLE_GAP_EVENT_DISCONNECT:
            ESP_LOGI(TAG, "disconnect reason=0x%x", event->disconnect.reason);
            advertise(true);
            break;
        case BLE_GAP_EVENT_ADV_COMPLETE:
            // the fast phase ended without a connection
            advertise(false);
            break;
        case BLE_GAP_EVENT_MTU:
            ESP_LOGI(TAG, "mtu=%d", event->mtu.value);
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
    ble_svc_gap_init();
    nimble_port_freertos_init(host_task);
    return ESP_OK;
}
