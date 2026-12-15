// Microphone capture: I2S0 PDM RX at 16 kHz, high-pass + gain, level log every period, ADPCM chunks
// (docs/protocol/ble.md), and a ring of the most recent PCM in PSRAM that the USB dump (console `dump`) reads. Pins and
// settings: menuconfig "Memory recorder".
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

#define MR_CAPTURE_RATE_HZ 16000

// boot_id goes into every chunk header (docs/protocol/ble.md, "Chunks").
esp_err_t mr_capture_start(uint32_t boot_id);

// Changes the gain while running (the Kconfig value is the default at boot).
void mr_capture_set_gain_db(int db);

// Muted: the chunk in progress is closed, the microphone stops, no chunk is made until unmuted (Control MUTE).
void mr_capture_set_muted(bool muted);

// Called after each chunk is stored, with whether the buffer was empty before it (Status is notified then).
typedef void (*mr_capture_chunk_listener_t)(bool buffer_was_empty);
void mr_capture_set_chunk_listener(mr_capture_chunk_listener_t listener);
int mr_capture_gain_db(void);

// Freezes the recent-audio ring (new audio is no longer stored, capture and levels go on) and returns how many of
// the most recent samples, at most want_samples, are available. The ring resumes by itself after
// CONFIG_MR_DUMP_HOLD_S seconds without a read, or with mr_capture_resume().
size_t mr_capture_freeze(size_t want_samples);
// Copies frozen samples [offset, offset + n) of that window. Returns the number copied, 0 when not frozen.
size_t mr_capture_read_frozen(size_t offset, int16_t *dst, size_t n);
void mr_capture_resume(void);
