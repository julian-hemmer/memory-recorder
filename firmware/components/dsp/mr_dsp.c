#include "mr_dsp.h"

#include <math.h>

static int16_t sat16(int32_t v) {
    return (int16_t)(v > INT16_MAX ? INT16_MAX : (v < INT16_MIN ? INT16_MIN : v));
}

void mr_hpf_init(mr_hpf_t *f, float cutoff_hz, float rate_hz) {
    f->x1 = 0;
    f->y_q8 = 0;
    f->a_q15 = cutoff_hz > 0 ? (int32_t)lroundf(expf(-2.0f * (float)M_PI * cutoff_hz / rate_hz) * 32768.0f) : 0;
}

void mr_hpf_process(mr_hpf_t *f, int16_t *buf, size_t n) {
    if (f->a_q15 == 0) {
        return;
    }
    for (size_t i = 0; i < n; i++) {
        int32_t x = buf[i];
        f->y_q8 = (int32_t)((x - f->x1) * 256 + (((int64_t)f->a_q15 * f->y_q8) >> 15));
        f->x1 = x;
        buf[i] = sat16((f->y_q8 + 128) >> 8);
    }
}

int32_t mr_gain_q8_from_db(float db) {
    return (int32_t)lroundf(powf(10.0f, db / 20.0f) * 256.0f);
}

size_t mr_gain_apply(int16_t *buf, size_t n, int32_t gain_q8) {
    size_t clipped = 0;
    for (size_t i = 0; i < n; i++) {
        int32_t v = (int32_t)(((int64_t)buf[i] * gain_q8 + 128) >> 8);
        if (v > INT16_MAX || v < INT16_MIN) {
            clipped++;
        }
        buf[i] = sat16(v);
    }
    return clipped;
}

void mr_level_reset(mr_level_t *l) {
    l->sumsq = 0;
    l->n = 0;
    l->peak = 0;
}

void mr_level_add(mr_level_t *l, const int16_t *buf, size_t n) {
    for (size_t i = 0; i < n; i++) {
        int32_t v = buf[i];
        l->sumsq += (uint64_t)((int64_t)v * v);
        int32_t a = v < 0 ? -v : v;
        if (a > l->peak) {
            l->peak = a;
        }
    }
    l->n += (uint32_t)n;
}

static float to_dbfs(double ratio_power) {
    if (ratio_power <= 0) {
        return MR_LEVEL_FLOOR_DBFS;
    }
    float db = (float)(10.0 * log10(ratio_power));
    return db < MR_LEVEL_FLOOR_DBFS ? MR_LEVEL_FLOOR_DBFS : db;
}

float mr_level_rms_dbfs(const mr_level_t *l) {
    if (l->n == 0) {
        return MR_LEVEL_FLOOR_DBFS;
    }
    return to_dbfs((double)l->sumsq / l->n / (32768.0 * 32768.0));
}

float mr_level_peak_dbfs(const mr_level_t *l) {
    double r = l->peak / 32768.0;
    return to_dbfs(r * r);
}
