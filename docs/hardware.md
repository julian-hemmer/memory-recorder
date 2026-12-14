# Hardware

## Board: Seeed Studio XIAO ESP32-S3 Sense

| Part | Detail |
|---|---|
| SoC | ESP32-S3R8: dual-core Xtensa LX7 up to 240 MHz, Wi-Fi + BLE 5, **8 MB octal PSRAM** |
| Flash | 8 MB (QIO) |
| Microphone | PDM microphone on the Sense expansion board: **CLK GPIO42, DATA GPIO41**, read with I2S0 (the only S3 port that converts PDM to PCM) |
| User LED | GPIO21, active low (to confirm at bring-up) |
| microSD slot | on the Sense board, SPI: SCK GPIO7, MISO GPIO8, MOSI GPIO9, **CS GPIO21 = the user LED pin**: using the SD card means giving up the LED (to confirm) |
| Camera | OV2640/OV3660 on the Sense board: **ribbon unplugged** (not used, saves power). The Sense board itself stays on: the microphone is on it |
| USB | USB-C, native USB-Serial-JTAG (console and flashing, no driver needed) |
| Battery | BAT+/BAT− pads under the board, charged over USB-C. **No battery voltage divider on the board** |

## Current setup (December 2026)

- Powered by USB-C only, the battery is not soldered yet.
- Camera ribbon unplugged, Sense board attached.

## To do once the battery is soldered

- A 3.7 V LiPo on BAT+/BAT− (mind the polarity; there is no reverse-polarity protection).
- Battery measurement: a 2 × 100 kΩ divider from BAT+ to an ADC pin (for example A0 / GPIO1) and GND, read with the
  calibrated ADC driver. Value reported in Status `battery_mv`. A 100 nF capacitor on the ADC pin steadies the reading.
- Measuring current: see [power.md](power.md).

## Enclosure

The microphone port must face an opening in the case. Every case change needs a listening test (record the same
scene with and without the case, compare the transcripts).
