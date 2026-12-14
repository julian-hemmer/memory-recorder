// User LED (docs/hardware.md). Pin and polarity come from menuconfig ("Memory recorder").
#pragma once
#include <stdbool.h>

void mr_led_init(void);
void mr_led_set(bool on);
