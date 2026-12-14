// CRC-32 (IEEE 802.3, reflected, as zlib.crc32 and binascii.crc32 in Python). Pure C.
#pragma once
#include <stddef.h>
#include <stdint.h>

// Chainable like zlib: start with crc = 0, then crc = mr_crc32(crc, next_part, len).
uint32_t mr_crc32(uint32_t crc, const void *data, size_t len);
