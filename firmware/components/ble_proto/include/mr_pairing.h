// Who may connect and pair (docs/protocol/ble.md, "Security"): new pairings only inside a pairing window (the first
// seconds after power-on, or after the `pair` console command). Pure C, tested in firmware/test_host/test_pairing.c.
#pragma once
#include <stdbool.h>
#include <stdint.h>

typedef struct {
    uint64_t open_until_ms;  // uptime; the window is open while now < open_until_ms
} mr_pairing_window_t;

void mr_pairing_window_open(mr_pairing_window_t *w, uint64_t now_ms, uint32_t duration_ms);
void mr_pairing_window_close(mr_pairing_window_t *w);
bool mr_pairing_window_is_open(const mr_pairing_window_t *w, uint64_t now_ms);
// Seconds left (rounded up), 0 when closed.
uint32_t mr_pairing_window_left_s(const mr_pairing_window_t *w, uint64_t now_ms);

// A central just connected. With encryption required, an unknown central is only kept while the window is open
// (it is about to pair); a bonded one always is. Without encryption (development), everyone is kept.
bool mr_pairing_accept_connection(bool require_encryption, bool peer_bonded, bool window_open);

// A bonded central starts pairing again (it lost its keys): allowed, replacing the old bond, only in the window.
bool mr_pairing_allow_repeat(bool window_open);
