// Memory recorder pin.
// Logs the chip and PSRAM, starts BLE advertising (docs/protocol/ble.md), captures the microphone into ADPCM chunks
// and a ring of recent audio that the USB console can dump, and blinks the LED. Chunks, buffer and GATT come next
// (docs/ROADMAP.md).
#include <inttypes.h>

#include "esp_app_desc.h"
#include "esp_log.h"
#include "esp_pm.h"
#include "esp_psram.h"
#include "esp_random.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mr_ble.h"
#include "mr_capture.h"
#include "mr_console.h"
#include "mr_led.h"

static const char *TAG = "main";

static void configure_power(void) {
    // 80 MHz max: enough for capture + ADPCM + BLE (docs/power.md). Light sleep stays off for now.
    esp_pm_config_t pm = {.max_freq_mhz = 80, .min_freq_mhz = 40, .light_sleep_enable = false};
    esp_err_t err = esp_pm_configure(&pm);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "esp_pm_configure: %s", esp_err_to_name(err));
    }
}

void app_main(void) {
    const esp_app_desc_t *app = esp_app_get_description();
    ESP_LOGI(TAG, "memory-recorder firmware %s (IDF %s)", app->version, app->idf_ver);
    ESP_LOGI(TAG, "PSRAM: %u bytes", (unsigned)esp_psram_get_size());

    configure_power();
    mr_led_init();
    ESP_ERROR_CHECK(mr_ble_start());
    // after BLE start: with the radio on, esp_random() is a true random number
    uint32_t boot_id = esp_random();
    mr_ble_set_boot_id(boot_id);
    mr_capture_set_chunk_listener(mr_ble_chunk_stored);
    ESP_ERROR_CHECK(mr_capture_start(boot_id));
    ESP_ERROR_CHECK(mr_console_start());

    for (;;) {
        // a slow blink while recording, a fast one while the pairing window is open
        bool pairing = mr_ble_pairing_window_left_s() > 0;
        mr_led_set(true);
        vTaskDelay(pdMS_TO_TICKS(50));
        mr_led_set(false);
        vTaskDelay(pdMS_TO_TICKS(pairing ? 200 : 1950));
    }
}
