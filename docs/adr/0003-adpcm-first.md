# 0003. Start with IMA ADPCM, evaluate Opus on measurements

- Status: accepted
- Date: 2026-12-14

## Context

The codec sets the CPU load (power), the radio time (power) and the buffer duration. IMA ADPCM (4:1, 64 kbit/s at
16 kHz) costs almost no CPU, and a bit-exact encoder/decoder pair already exists and is tested (from the proof of
concept). Opus at 16–24 kbit/s is 3–4 × smaller but its encoder takes a noticeable share of an 80 MHz CPU.

## Decision

Use IMA ADPCM (`ima_adpcm_256`) for v1. Re-evaluate in milestone M4 with current measurements: capture + ADPCM +
BLE vs capture + Opus + BLE, and Whisper accuracy on both.

## Consequences

- 8 MB of PSRAM holds about 16 minutes of audio.
- The protocol already carries a codec id, so adding Opus is backward compatible.
