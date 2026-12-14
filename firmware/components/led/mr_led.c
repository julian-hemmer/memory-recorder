#include "mr_led.h"

#include "driver/gpio.h"
#include "sdkconfig.h"

#ifdef CONFIG_MR_LED_ACTIVE_LOW
#define LED_LEVEL(on) ((on) ? 0 : 1)
#else
#define LED_LEVEL(on) ((on) ? 1 : 0)
#endif

void mr_led_init(void) {
    gpio_config_t cfg = {
        .pin_bit_mask = 1ULL << CONFIG_MR_LED_GPIO,
        .mode = GPIO_MODE_OUTPUT,
    };
    gpio_config(&cfg);
    mr_led_set(false);
}

void mr_led_set(bool on) {
    gpio_set_level(CONFIG_MR_LED_GPIO, LED_LEVEL(on));
}
