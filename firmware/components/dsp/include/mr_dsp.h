// Audio clean-up after the PDM-to-PCM converter: high-pass (DC removal), saturating gain, level meter.
// Pure C (no ESP-IDF calls) so it is unit-tested on the host (firmware/test_host/test_dsp.c).
#pragma once
#include <stddef.h>
#include <stdint.h>

// One-pole high-pass y[n] = x[n] - x[n-1] + a * y[n-1], state kept with 8 extra fractional bits.
typedef struct {
    int32_t a_q15;  // pole, 0 = bypass
    int32_t x1;
    int32_t y_q8;
} mr_hpf_t;

// cutoff_hz <= 0 disables the filter.
void mr_hpf_init(mr_hpf_t *f, float cutoff_hz, float rate_hz);
// Filters in place, saturating to int16.
void mr_hpf_process(mr_hpf_t *f, int16_t *buf, size_t n);

// Gain as a Q8 multiplier (256 = 0 dB).
int32_t mr_gain_q8_from_db(float db);
// Multiplies in place, saturating to int16; returns the number of samples that clipped.
size_t mr_gain_apply(int16_t *buf, size_t n, int32_t gain_q8);

// Level over a period: RMS and peak in dBFS (0 dBFS = 32768).
typedef struct {
    uint64_t sumsq;
    uint32_t n;
    int32_t peak;  // largest |sample|
} mr_level_t;

#define MR_LEVEL_FLOOR_DBFS (-120.0f)

void mr_level_reset(mr_level_t *l);
void mr_level_add(mr_level_t *l, const int16_t *buf, size_t n);
float mr_level_rms_dbfs(const mr_level_t *l);   // MR_LEVEL_FLOOR_DBFS when silent or empty
float mr_level_peak_dbfs(const mr_level_t *l);  // MR_LEVEL_FLOOR_DBFS when silent or empty
