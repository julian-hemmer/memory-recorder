// BLE peripheral: advertising and the GATT service of docs/protocol/ble.md (Control, Data, Status).
#pragma once
#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"

// 128-bit UUIDs in little-endian byte order (as NimBLE's BLE_UUID128_INIT expects).
// Service: 4d520001-66ae-4c5e-a428-0a139dadbf9c; characteristics differ in the 4d52xxxx part.
#define MR_UUID128(short16)                                                                                       \
    0x9c, 0xbf, 0xad, 0x9d, 0x13, 0x0a, 0x28, 0xa4, 0x5e, 0x4c, 0xae, 0x66, ((short16) & 0xff), ((short16) >> 8), \
        0x52, 0x4d

#define MR_UUID_SERVICE 0x0001
#define MR_UUID_CONTROL 0x0002
#define MR_UUID_DATA 0x0003
#define MR_UUID_STATUS 0x0004

// Initialises NVS, the controller and NimBLE, registers the GATT service, then advertises as MemRec-XXXX.
esp_err_t mr_ble_start(void);

// The boot_id reported in Status (the same one the chunks carry).
void mr_ble_set_boot_id(uint32_t boot_id);

// Called by the capture after each stored chunk: Status is notified when the buffer was empty before.
void mr_ble_chunk_stored(bool buffer_was_empty);
