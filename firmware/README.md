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
# once: create sdkconfig from sdkconfig.defaults (it runs a full clean, so do not repeat it on every build)
docker run --rm -v "$PWD":/project -w /project -u "$(id -u):$(id -g)" -e HOME=/tmp \
  espressif/idf:v6.1.1 idf.py set-target esp32s3
# then
docker run --rm -v "$PWD":/project -w /project -u "$(id -u):$(id -g)" -e HOME=/tmp \
  espressif/idf:v6.1.1 idf.py build
```

Or with a local [ESP-IDF v6.1.1 install](https://docs.espressif.com/projects/esp-idf/en/v6.1.1/esp32s3/get-started/):
`idf.py set-target esp32s3` once, then `idf.py build`.

## Flash and monitor

Before the first flash:

- **Clip the antenna** onto the U.FL connector of the XIAO. The board has no built-in antenna: without it, BLE
  only reaches a few centimetres.
- **Join the `dialout` group** (the board shows up as `/dev/ttyACM0`, owned by `root:dialout`):
  `sudo usermod -aG dialout $USER`, then log out and back in. `id` must list `dialout`. Avoid `sudo idf.py` or
  `sudo docker run`: `build/` would then belong to root.
- **Ubuntu: stop ModemManager** unless the machine has a cellular modem. It probes every new `/dev/ttyACM*` and
  breaks flashing: `sudo systemctl disable --now ModemManager`.

```bash
idf.py -p /dev/ttyACM0 flash monitor
```

From Docker, pass the device and the `dialout` group (with `-u`, the container does not inherit your groups; 20 is
`dialout` on Debian and Ubuntu, check with `getent group dialout`) and `-it` so the monitor is interactive:

```bash
docker run --rm -it -v "$PWD":/project -w /project -u "$(id -u):$(id -g)" -e HOME=/tmp \
  --device /dev/ttyACM0 --group-add 20 espressif/idf:v6.1.1 idf.py -p /dev/ttyACM0 flash monitor
```

Leave the monitor with `Ctrl+]`. **Only one program may hold the port**: close any running monitor (or a
forgotten container, see `docker ps`) before flashing. Otherwise esptool fails with `device reports readiness to
read but returned no data (… multiple access on port?)` part way through, the app is not written, and the board
boots without it (no log, no BLE).

If flashing still fails, add `-b 115200`, or hold **BOOT**, press **RESET**, release BOOT, retry, then press
**RESET** once flashed. A complete flash ends with `Writing at 0x00010000` (the app) and `Hash of data verified.`

Expected log:

```
I (…) main: memory-recorder firmware 0.0.0 (IDF v6.1.1)
I (…) main: PSRAM: 8388608 bytes
I (…) ble: advertising as MemRec-XXXX
```

Then `uv run relay scan` in `../relay` (or `bluetoothctl scan on`) shows the pin, at about −30 dBm next to the PC:

```
AA:BB:CC:DD:EE:F2  pin-ddeef2  MemRec-EEF2  -30 dBm
```

The BLE address is the chip MAC (printed by esptool) + 2. If the log shows `advertising` but the scan finds
nothing, check the antenna.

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
