# firmware

The pin's firmware: ESP-IDF **v6.1.1**, C, NimBLE, for the XIAO ESP32-S3 Sense ([hardware](../docs/hardware.md)).
It captures audio, encodes it, buffers it in PSRAM and serves it over the [BLE protocol](../docs/protocol/ble.md).

Current state: it logs the firmware version and PSRAM size, advertises as `MemRec-XXXX` with the service UUID,
blinks the LED every 2 s, and captures the microphone (16 kHz, high-pass, gain, level log every 10 s). The audio is
cut into 10 s IMA ADPCM [chunks](../docs/protocol/ble.md#chunks) that wait in a PSRAM buffer for the relay's ACK
(about 12 minutes) and are served over BLE by the [GATT service](#ble-gatt-service) to bonded relays only
([pairing](#pairing-bonding)), and kept as PCM in a ring of the last minute that you can
[download over USB](#listening-test-usb-dump). Next: mute, deep sleep and power work (label `area:firmware`).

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
| `components/ble/` | NimBLE peripheral: advertising, GATT service (Control, Data, Status), TX task, bonding |
| `components/ble_proto/` | Control requests and responses, Status, Data frames, pairing policy (pure C, conformance-tested by the relay) |
| `components/led/` | user LED |
| `components/capture/` | PDM microphone on I2S0, clean-up, level log, ring of recent audio in PSRAM |
| `components/chunkbuf/` | buffer of chunks waiting for an ACK: pure-C logic (`mr_chunkbuf`) and its thread-safe instance in PSRAM (`mr_chunkstore`) |
| `components/chunker/` | cuts the PCM into chunks of ADPCM blocks with their 32-byte header (pure C) |
| `components/dsp/` | high-pass, saturating gain, level meter (pure C) |
| `components/pcm_ring/` | ring of the most recent samples (pure C) |
| `components/usb_console/` | line commands on the USB console: `pair`, `bonds`, `unpair`, `gain`, `chunks`, `ack`, `dump`, `frame`, `resume`, `help` |
| `components/dumpfmt/` | text framing of the USB dump: base64 frames with CRC (pure C) |
| `components/crc32/` | CRC-32, same as Python's `zlib.crc32` (pure C): chunk payloads and the USB dump |
| `tools/ble_smoke.py` | downloads, checks and ACKs chunks over BLE, writes them as a WAV (run from `relay/`) |
| `tools/serial_dump.py` | downloads the recent audio over USB into a WAV (`uv run`, PEP 723) |
| `test_host/` | host unit tests for pure-C components and the dump round trip: `make -C test_host test` |
| `version.txt` | firmware version (managed by release-please, shown in the boot log and in Status) |

`sdkconfig` is generated and gitignored: put defaults in `sdkconfig.defaults`, and options of our own in
`main/Kconfig.projbuild`.

## Microphone level

Every 10 s the log shows the level of the cleaned-up audio:

```
I (…) capture: rms -41.3 dBFS  peak -17.8 dBFS  clipped 0  overflows 0 (+0)  gain 20 dB  heap 283412  psram 6274316
```

- Speak normally at arm's length: the **peak** should land around **−20 to −6 dBFS** with `clipped 0`. Adjust live
  in the monitor with `gain 26` (or `gain 14`), then put the value you keep in menuconfig
  (`Memory recorder → Microphone → Gain at boot`, `CONFIG_MR_MIC_GAIN_DB`).
- `overflows` must stay at 0 (lost DMA buffers: the capture task fell behind).
- `all samples are zero` means the microphone answers on the other PDM slot: switch `MR_MIC_SLOT` to right.

## Chunks

Every 10.005 s (317 ADPCM blocks, `CONFIG_MR_CHUNK_BLOCKS`) a chunk is closed and logged:

```
I (…) chunkbuf: 74 chunks of 81184 bytes in PSRAM, about 12.3 min of audio (reserve 256 KB)
I (…) capture: chunks: boot_id 5e1f09a2, 317 ADPCM blocks (160085 samples, 81152 bytes)
I (…) capture: chunk 0: 160085 samples from 1532 ms, 81152 bytes, crc 1b3c5d7e; buffer 1/74, dropped 0
I (…) capture: chunk 1: 160085 samples from 11537 ms, 81152 bytes, crc 8a9b0c1d; buffer 2/74, dropped 0
```

`seq` counts from 0 at each boot with no gaps, and consecutive chunks start 10005 ms apart. When the capture loses
audio (an I2S overflow), the open chunk is closed early, so its timeline stays contiguous, and the next one is
flagged `GAP_BEFORE` and dated again. `start_uptime_ms` comes from a sample clock, re-anchored on each overflow.
The header layout is checked against the relay's parser by `relay/tests/test_firmware_chunker.py`.

Finished chunks wait in the **chunk buffer** until the relay ACKs them. Its size comes from the PSRAM left at boot
(`CONFIG_MR_CHUNK_PSRAM_RESERVE_KB` stays free): about 12 minutes with the 60 s USB dump ring, about 15 with the ring
off (`CONFIG_MR_DUMP_RING_S=0`). When it is full the oldest chunk is overwritten and `dropped` goes up; its seq is
never reused, so the relay sees it missing. Until BLE is there, nothing ACKs: after about 12 minutes every new chunk
drops the oldest. To look at the buffer and play the relay by hand in the monitor:

```
chunks          → buffer 74/74 chunks: seq 3..76, dropped 3
ack 3           → ack 3: OK
ack all         → acked 73 chunks
```

## BLE GATT service

The service of [docs/protocol/ble.md](../docs/protocol/ble.md): Control (write + indicate: GET, ACK, MUTE, SLEEP),
Data (notify: chunk frames sized from the MTU), Status (read + notify: on changes, when a chunk arrives in an empty
buffer, and every 60 s). After connecting, the pin asks for the 2M PHY and 251-byte packets. One TX task sends
everything in order: a response is confirmed before the Data frames of its GET, and notifications wait while
NimBLE is out of buffers.

### Pairing (bonding)

Only bonded centrals may use the service (`CONFIG_MR_BLE_REQUIRE_ENCRYPTION=y`): LE Secure Connections, Just Works
(the pin has no screen or button), keys kept in NVS so they survive reboots. A **new** central may pair only during
the **pairing window**: the first 120 s after power-on (`CONFIG_MR_BLE_PAIRING_WINDOW_S`), or 120 s after typing
`pair` in the monitor. The LED blinks fast while the window is open, and it closes as soon as a pairing succeeds.
Outside the window an unknown central is disconnected right away (`… is not bonded and the pairing window is
closed: refused`). Up to 3 bonds (`CONFIG_BT_NIMBLE_MAX_BONDS`).

**After updating to this version, recreate `sdkconfig`** so it picks up bonding and NVS storage from
`sdkconfig.defaults` (an older one keeps bonds in RAM only, or has encryption off):

```bash
rm sdkconfig && idf.py set-target esp32s3   # in Docker as in "Build"
```

Pair the PC once, inside the window (`relay pair` will do this, #16):

```bash
bluetoothctl
[bluetooth]# scan le          # wait for MemRec-XXXX, then
[bluetooth]# pair AA:BB:CC:DD:EE:F2
[bluetooth]# trust AA:BB:CC:DD:EE:F2
[bluetooth]# scan off
[bluetooth]# quit
```

The monitor shows `bonded with …; pairing window closed`. From then on the PC connects at any time and the link is
encrypted with the stored keys. Console commands: `bonds` (bonded centrals and the window), `pair` (open the window
again), `unpair all` (forget every bond; on the PC also run `bluetoothctl remove AA:BB:…`).

### Smoke test

From the paired PC, until the relay's session exists (#12). Wait for a few chunks (or `chunks` in the monitor),
then:

```bash
cd relay && uv run python ../firmware/tools/ble_smoke.py --count 3 -o ../ble.wav
```

```
connected to AA:BB:CC:DD:EE:F2, MTU 247
status: Status(protocol_version=1, state=<State.RECORDING: 0>, … ready_chunks=4, capacity_chunks=74, …)
chunk 0: 160085 samples from 1532 ms, 342 frames, 81184 bytes in … s (… kB/s), CRC ok
  ACK 0: OK
…
```

`ble.wav` (IMA ADPCM) plays in VLC, `ffplay` or `sox`: that audio went through the chunker, the PSRAM buffer and
BLE. Delete it after listening. `--no-ack` leaves the chunks on the pin.

## Listening test (USB dump)

The pin keeps the last 60 s of audio in PSRAM (`CONFIG_MR_DUMP_RING_S`). To hear it, without BLE or server:

1. Record a scene: talk near the pin for a while (it records all the time from boot).
2. **Close `idf.py monitor`** (only one program may use the port), then within a minute:

   ```bash
   uv run firmware/tools/serial_dump.py -s 30 -o pin.wav
   ```

   The tool sends `dump 30` to the console, receives base64 frames with a CRC each, asks again for damaged ones,
   writes `pin.wav` (16 kHz mono) and prints its RMS and peak. It does not reset the board. During the dump the
   ring stops recording and the logs are muted; both come back with `resume` (sent by the tool) or after 30 s.
3. Compare with a phone recording of the same scene, from the same place. Do it **with and without the case**
   (see [hardware](../docs/hardware.md#enclosure)): the case must not muffle the voices.

Recordings are personal data: keep them out of the repository and delete them after the test.

## Stopping everything

| To stop | Do |
|---|---|
| `idf.py monitor` | `Ctrl+]` |
| a container left running (monitor in another terminal, closed window) | `docker ps --filter ancestor=espressif/idf:v6.1.1` to see it, `docker stop $(docker ps -q --filter ancestor=espressif/idf:v6.1.1)` to stop it (`--rm` then deletes it) |
| `serial_dump.py` | `Ctrl+C`: it still sends `resume` on the way out |
| a dump left hanging (ring frozen, logs muted) | type `resume` in the monitor, or wait 30 s (`CONFIG_MR_DUMP_HOLD_S`) |
| `relay scan` | ends by itself after 5 s; `Ctrl+C` otherwise |
| a flash that failed part way | nothing to stop: close whatever holds the port and flash again (the board has no app until then) |
| **the pin recording** | **unplug the USB-C**. There is no off or mute switch yet (#8) and no battery: without power it stops, and the audio in PSRAM is gone. Once a battery is soldered, unplugging is no longer enough |
| the firmware for good | `idf.py -p /dev/ttyACM0 erase-flash`: the board then runs nothing until the next flash |

Check that nothing uses the port any more: `fuser -v /dev/ttyACM0` prints nothing.

To undo the PC setup from [Flash and monitor](#flash-and-monitor): `sudo systemctl enable --now ModemManager` and
`sudo gpasswd -d $USER dialout` (log out and back in). Delete the WAV files of your listening tests (`rm pin.wav`):
they are recordings of people.

## Code style

`clang-format` (config at the repository root) runs in pre-commit and CI. Keep pure logic (codec, buffer, protocol
encoding) free of ESP-IDF calls so it can be unit-tested on the host in `test_host/`.
