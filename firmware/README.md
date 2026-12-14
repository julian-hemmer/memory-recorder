# firmware

The pin's firmware: ESP-IDF **v6.1.1**, C, NimBLE, for the XIAO ESP32-S3 Sense ([hardware](../docs/hardware.md)).
It captures audio, encodes it, buffers it in PSRAM and serves it over the [BLE protocol](../docs/protocol/ble.md).

Current state: bring-up skeleton. It logs the firmware version and PSRAM size, advertises as `MemRec-XXXX` with the
service UUID, and blinks the LED every 2 s. Capture, buffer and GATT service are the next issues
(label `area:firmware`).

## Build

With Docker (same image as CI, nothing to install):

```bash
cd firmware
docker run --rm -v "$PWD":/project -w /project -u "$(id -u):$(id -g)" -e HOME=/tmp \
  espressif/idf:v6.1.1 idf.py set-target esp32s3 build
```

Or with a local [ESP-IDF v6.1.1 install](https://docs.espressif.com/projects/esp-idf/en/v6.1.1/esp32s3/get-started/):
`idf.py set-target esp32s3 && idf.py build` (`set-target` is only needed once; it creates `sdkconfig` from
`sdkconfig.defaults`).

## Flash and monitor

Plug the board over USB-C (it shows up as `/dev/ttyACM0`; your user must be in the `dialout` group).

```bash
idf.py -p /dev/ttyACM0 flash monitor
```

From the Docker image, add `--device /dev/ttyACM0` to `docker run` and use the same command. If flashing fails,
hold **BOOT**, press **RESET**, release BOOT, and retry.

Expected log:

```
I (…) main: memory-recorder firmware 0.0.0 (IDF v6.1.1)
I (…) main: PSRAM: 8388608 bytes
I (…) ble: advertising as MemRec-XXXX
```

Then `uv run relay scan` in `../relay` (or `bluetoothctl scan on`) shows the pin.

## Layout

| Path | What |
|---|---|
| `main/` | `app_main`, project Kconfig (menu "Memory recorder") |
| `components/adpcm/` | IMA ADPCM encoder, bit-exact with the server's decoder |
| `components/ble/` | NimBLE peripheral: advertising, next the GATT service |
| `components/led/` | user LED |
| `test_host/` | host unit tests for pure-C components: `make -C test_host test` |
| `version.txt` | firmware version (managed by release-please, shown in the boot log and in Status) |

`sdkconfig` is generated and gitignored: put defaults in `sdkconfig.defaults`, and options of our own in
`main/Kconfig.projbuild`.

## Code style

`clang-format` (config at the repository root) runs in pre-commit and CI. Keep pure logic (codec, buffer, protocol
encoding) free of ESP-IDF calls so it can be unit-tested on the host in `test_host/`.
