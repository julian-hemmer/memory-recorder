# Recorder firmware (Rust) and ESP32-S3 emulator

Rust firmware for the memory recorder pin (Seeed XIAO ESP32-S3 Sense), plus everything needed to develop it without the board: the firmware runs inside Espressif's QEMU, and your PC microphone is streamed to it as if it were the PDM microphone.

The ESP-IDF firmware in [`../firmware`](../firmware) is untouched. The ADPCM encoder here is checked byte for byte against its C encoder (`firmware/components/adpcm`).

```
PC microphone ──► recorder (host tool) ──► emulated UART ──► ESP32-S3 firmware (QEMU)
 or WAV / synth    resample to 16 kHz        MIC1 lines        IMA ADPCM, 8-block chunks
                                                                       │
 recordings/emulator.wav ◄── decode + verify ◄── REC1 frames ◄─────────┘
```

## Install

Linux (Debian, Ubuntu, Fedora, Arch, openSUSE) and macOS. On Windows use WSL2 with Ubuntu.

```bash
git clone <repo> && cd memory-recorder/firmware-rs
./install.sh
```

The script installs build dependencies, Rust (rustup), the ESP32-S3 Rust toolchain (`espup`, `espflash`), the pinned Espressif QEMU build (SHA-256 verified), then builds the host tool and the firmware image. Count on about 3 GB of disk and 10 minutes.

## Use

```bash
./recorder doctor                                  # check QEMU, firmware image, microphone
./recorder emulate                                 # live microphone, Ctrl-C to stop
./recorder emulate --seconds 10                    # 10 s of microphone
./recorder emulate --source wav --file talk.wav    # any WAV, any rate, mono or stereo
./recorder emulate --source synth --seconds 5      # built-in test signal, no hardware needed
./recorder devices                                 # list microphones
./recorder emulate --device "USB"                  # pick a microphone by name
```

Each run writes `recordings/emulator.wav`: the audio decoded from what the emulated firmware produced, so you hear exactly what the pin would have uploaded. The summary prints chunk count, compression ratio, SNR against the input, and whether the firmware flushed its final chunk. `--min-snr 20` turns it into a pass/fail check.

`make` targets: `install`, `image`, `doctor`, `demo`, `mic`, `test`, `lint`, `clean`.

## What runs where

| Part | Crate | Notes |
|---|---|---|
| Audio pipeline | `recorder-core` | `no_std`: IMA ADPCM (256-byte blocks, 505 samples), CRC-32, base64, chunker, frame and link formats |
| Firmware | `recorder-fw` | `esp-hal` on ESP32-S3, reads audio lines on UART0, prints ADPCM frames |
| Host tool | `recorder-host` | QEMU launcher, microphone capture (`cpal`), resampler, capture verifier |

The ADPCM stream follows the format in `docs/protocol/ingest.md` (`ima_adpcm_256`).

## Serial link

Host to firmware, one line per 20 ms of 16 kHz mono audio:

```
MIC1 <base64 of 320 little-endian i16 samples>
END
```

Firmware to host, one line per chunk of 8 blocks:

```
REC1 <boot id> <seq> <sample rate> <blocks> <final 0|1> <crc32> <base64 ADPCM>
```

The firmware prints `READY` once it listens. The host checks the CRC and the sequence of every frame and fails on a gap.

## Tests

```bash
make test
```

Unit and property tests for every codec stage, a byte-for-byte parity check with the C encoder in `firmware/components/adpcm` (skipped without gcc), an independent check that ffmpeg's decoder reads the ADPCM stream (skipped without ffmpeg), and two emulator tests that boot the firmware in QEMU (skipped when QEMU or the image is absent).

## Limits of the emulation

QEMU does not model the PDM microphone, I2S, Wi-Fi or the camera, which is why audio enters through the UART. Timing, DMA behaviour, power draw and real microphone noise still need the board. The next hardware step is a second audio source in `recorder-fw` that reads the PDM microphone (I2S0, clock GPIO42, data GPIO41) and feeds the same chunker.
