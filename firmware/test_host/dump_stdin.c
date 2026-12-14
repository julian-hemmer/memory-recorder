// Host tool: raw s16le mono on stdin -> the same MRDUMP lines the pin's `dump` command prints.
// Used by test_dump_roundtrip.py to check firmware/tools/serial_dump.py against the C framing.
#include <stdio.h>
#include <stdlib.h>

#include "mr_dumpfmt.h"

int main(void) {
    size_t cap = 1 << 16, n = 0, got;
    int16_t *pcm = malloc(cap * sizeof(int16_t));
    while (pcm && (got = fread(pcm + n, sizeof(int16_t), cap - n, stdin)) > 0) {
        n += got;
        if (n == cap) {
            cap *= 2;
            pcm = realloc(pcm, cap * sizeof(int16_t));
        }
    }
    if (!pcm) {
        return 1;
    }
    uint32_t frames = (uint32_t)((n + MR_DUMP_FRAME_SAMPLES - 1) / MR_DUMP_FRAME_SAMPLES);
    char line[MR_DUMP_LINE_MAX];
    fputs("I (123) capture: some log line that the decoder must skip\n", stdout);
    mr_dump_begin_line(line, sizeof line, 16000, (uint32_t)n, frames);
    fputs(line, stdout);
    uint32_t total = 0;
    for (uint32_t f = 0; f < frames; f++) {
        size_t off = (size_t)f * MR_DUMP_FRAME_SAMPLES;
        size_t len = n - off < MR_DUMP_FRAME_SAMPLES ? n - off : MR_DUMP_FRAME_SAMPLES;
        mr_dump_frame_line(line, sizeof line, f, pcm + off, len, &total);
        fputs(line, stdout);
    }
    mr_dump_end_line(line, sizeof line, frames, total);
    fputs(line, stdout);
    free(pcm);
    return 0;
}
