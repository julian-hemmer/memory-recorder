#include "mr_pairing.h"

void mr_pairing_window_open(mr_pairing_window_t *w, uint64_t now_ms, uint32_t duration_ms) {
    w->open_until_ms = now_ms + duration_ms;
}

void mr_pairing_window_close(mr_pairing_window_t *w) {
    w->open_until_ms = 0;
}

bool mr_pairing_window_is_open(const mr_pairing_window_t *w, uint64_t now_ms) {
    return now_ms < w->open_until_ms;
}

uint32_t mr_pairing_window_left_s(const mr_pairing_window_t *w, uint64_t now_ms) {
    return now_ms < w->open_until_ms ? (uint32_t)((w->open_until_ms - now_ms + 999) / 1000) : 0;
}

bool mr_pairing_accept_connection(bool require_encryption, bool peer_bonded, bool window_open) {
    return !require_encryption || peer_bonded || window_open;
}

bool mr_pairing_allow_repeat(bool window_open) {
    return window_open;
}
