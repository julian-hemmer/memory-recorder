# Firmware (phase 2, ESP-IDF, C)

Board: Seeed Studio XIAO ESP32-S3 Sense (ESP32-S3R8: 8 MB octal PSRAM, 8 MB flash). Keep the Sense expansion
board attached: the PDM microphone is on it. Only the camera ribbon is unplugged.

| What | Value |
|---|---|
| PDM mic | I2S0 (the only S3 port with PDM→PCM), CLK GPIO42, DATA GPIO41, 16 kHz, 16-bit mono |
| User LED | GPIO21 (probably active-low: check at bring-up) |
| Battery | 3.7 V 500 mAh LiPo on the BAT+/BAT− pads, charged over USB-C. No built-in voltage divider (phase 4: 2×100 kΩ on an ADC pin) |
| Power budget | 500 mAh / 9 h ≈ 55 mA average, Wi-Fi bursts included |

## Done so far

- `components/adpcm`: WAV-compatible IMA ADPCM encoder (256-byte blocks, 505 samples). It is bit-exact with the
  server's decoder: `server/tests/test_firmware_adpcm.py` compiles it with gcc and compares the bytes (`make test`).

## Next (see the plan)

1. Pin an ESP-IDF release here and build with the matching `espressif/idf:<tag>` image.
2. Skeleton: `main/`, `components/{capture,chunks,led,console}`, `sdkconfig.defaults` (8 MB flash QIO,
   `CONFIG_SPIRAM=y`, `CONFIG_SPIRAM_MODE_OCT=y`, console on USB-Serial-JTAG). `sdkconfig` stays out of git
   (it will hold the Wi-Fi password and the device token).
3. `tools/serial_dump.py`: captures from the board over USB (base64 frames + CRC) to a WAV, to listen to and to
   run through the server with `send_wav.py`.
4. With the board: bring-up, PDM capture, PSRAM chunk pool, listening tests in the red case, ADPCM on device,
   mute/sleep/LED states, 1 h soak on battery with current measurements.

The upload protocol the firmware will implement in phase 3 is in [../docs/protocol.md](../docs/protocol.md).
