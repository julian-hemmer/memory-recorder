// Text framing of the USB audio dump, decoded by firmware/tools/serial_dump.py:
//
//   MRDUMP BEGIN 1 <rate> <samples> <frames> <frame_samples>
//   MRDUMP F <index> <crc32 of the frame bytes, 8 hex> <base64 of s16le samples>
//   MRDUMP END <frames> <crc32 of all bytes, 8 hex>
//   MRDUMP ERR <message>
//
// Pure C, unit-tested on the host (firmware/test_host/test_dumpfmt.c and test_dump_roundtrip.py).
#pragma once
#include <stddef.h>
#include <stdint.h>

#define MR_DUMP_VERSION 1
#define MR_DUMP_FRAME_SAMPLES 512
// Longest line: "MRDUMP F " + index + crc + base64 of 1024 bytes (1368 chars) + "\n".
#define MR_DUMP_LINE_MAX 1400

// Base64 (RFC 4648, with padding). out needs 4 * ((n + 2) / 3) + 1 bytes. Returns the length written.
size_t mr_b64_encode(const uint8_t *in, size_t n, char *out);

// Each returns the line length (with the final '\n'), or 0 if it does not fit.
size_t mr_dump_begin_line(char *out, size_t size, uint32_t rate, uint32_t samples, uint32_t frames);
// Frames hold up to MR_DUMP_FRAME_SAMPLES samples. *bytes_crc gets the CRC of the frame's bytes chained onto its
// value on entry (pass a running total to get the whole-dump CRC).
size_t mr_dump_frame_line(char *out, size_t size, uint32_t index, const int16_t *samples, size_t n,
                          uint32_t *bytes_crc);
size_t mr_dump_end_line(char *out, size_t size, uint32_t frames, uint32_t total_crc);
