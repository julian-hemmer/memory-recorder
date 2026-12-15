// Host unit test of the audio clean-up: high-pass, gain, level meter.
#include <math.h>
#include <stdlib.h>

#include "mr_dsp.h"
#include "test_util.h"

enum { RATE = 16000, N = RATE };

static void tone(int16_t *buf, int n, double freq, double amp, double dc) {
    for (int i = 0; i < n; i++) {
        buf[i] = (int16_t)lround(dc + amp * sin(2 * M_PI * freq * i / RATE));
    }
}

// Peak |x| over the last half, once the filter has settled.
static int settled_peak(const int16_t *buf, int n) {
    int peak = 0;
    for (int i = n / 2; i < n; i++) {
        peak = abs(buf[i]) > peak ? abs(buf[i]) : peak;
    }
    return peak;
}

int main(void) {
    static int16_t buf[N];
    mr_hpf_t hpf;

    // DC offset is removed
    for (int i = 0; i < N; i++) {
        buf[i] = 1500;
    }
    mr_hpf_init(&hpf, 50, RATE);
    mr_hpf_process(&hpf, buf, N);
    CHECK(settled_peak(buf, N) <= 1, "DC left after the high-pass: %d", settled_peak(buf, N));

    // 1 kHz passes, with its DC offset removed
    tone(buf, N, 1000, 10000, -800);
    mr_hpf_init(&hpf, 50, RATE);
    for (int i = 0; i < N; i += 320) {  // in 20 ms blocks, as on the pin
        mr_hpf_process(&hpf, buf + i, 320);
    }
    int p = settled_peak(buf, N);
    CHECK(p > 9700 && p < 10300, "1 kHz through the high-pass: peak %d, want ~10000", p);

    // 20 Hz is attenuated (one pole at 50 Hz: about 0.37)
    tone(buf, N, 20, 10000, 0);
    mr_hpf_init(&hpf, 50, RATE);
    mr_hpf_process(&hpf, buf, N);
    p = settled_peak(buf, N);
    CHECK(p < 5000, "20 Hz through the high-pass: peak %d, want < 5000", p);

    // cutoff 0 = bypass
    tone(buf, 100, 1000, 1000, 300);
    int16_t copy[100];
    for (int i = 0; i < 100; i++) {
        copy[i] = buf[i];
    }
    mr_hpf_init(&hpf, 0, RATE);
    mr_hpf_process(&hpf, buf, 100);
    for (int i = 0; i < 100; i++) {
        CHECK(buf[i] == copy[i], "bypass changed sample %d", i);
    }

    // gain
    CHECK(mr_gain_q8_from_db(0) == 256, "0 dB = 256");
    CHECK(mr_gain_q8_from_db(20) == 2560, "20 dB = 2560, got %d", mr_gain_q8_from_db(20));
    CHECK(abs(mr_gain_q8_from_db(6) - 511) <= 1, "6 dB ~ 511, got %d", mr_gain_q8_from_db(6));
    int16_t g[4] = {100, -100, 20000, -20000};
    size_t clipped = mr_gain_apply(g, 4, mr_gain_q8_from_db(20));
    CHECK(g[0] == 1000 && g[1] == -1000, "x10: %d %d", g[0], g[1]);
    CHECK(g[2] == 32767 && g[3] == -32768, "saturation: %d %d", g[2], g[3]);
    CHECK(clipped == 2, "clipped count %zu", clipped);

    // level meter
    mr_level_t lvl;
    mr_level_reset(&lvl);
    CHECK(mr_level_rms_dbfs(&lvl) == MR_LEVEL_FLOOR_DBFS, "empty meter");
    tone(buf, N, 1000, 32767, 0);
    mr_level_add(&lvl, buf, N);
    CHECK(fabsf(mr_level_rms_dbfs(&lvl) + 3.01f) < 0.05f, "full-scale sine RMS %.2f dBFS", mr_level_rms_dbfs(&lvl));
    CHECK(fabsf(mr_level_peak_dbfs(&lvl)) < 0.01f, "full-scale sine peak %.2f dBFS", mr_level_peak_dbfs(&lvl));
    mr_level_reset(&lvl);
    tone(buf, N, 1000, 3277, 0);  // -20 dBFS peak
    mr_level_add(&lvl, buf, N);
    CHECK(fabsf(mr_level_peak_dbfs(&lvl) + 20.0f) < 0.05f, "-20 dBFS peak: %.2f", mr_level_peak_dbfs(&lvl));
    CHECK(fabsf(mr_level_rms_dbfs(&lvl) + 23.01f) < 0.05f, "-23 dBFS RMS: %.2f", mr_level_rms_dbfs(&lvl));
    mr_level_reset(&lvl);
    int16_t zeros[64] = {0};
    mr_level_add(&lvl, zeros, 64);
    CHECK(mr_level_peak_dbfs(&lvl) == MR_LEVEL_FLOOR_DBFS, "silence peak");
    CHECK(mr_level_rms_dbfs(&lvl) == MR_LEVEL_FLOOR_DBFS, "silence RMS");

    printf("%s: dsp\n", failures ? "FAILED" : "ok");
    return failures ? 1 : 0;
}
