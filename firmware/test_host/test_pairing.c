// Host unit test of the pairing policy: window timing and who may connect or pair again.
#include "mr_pairing.h"
#include "test_util.h"

int main(void) {
    mr_pairing_window_t w = {0};
    CHECK(!mr_pairing_window_is_open(&w, 0), "closed before opening");

    mr_pairing_window_open(&w, 0, 120000);  // at power-on
    CHECK(mr_pairing_window_is_open(&w, 0) && mr_pairing_window_is_open(&w, 119999), "open for 120 s");
    CHECK(!mr_pairing_window_is_open(&w, 120000), "closed at 120 s");
    CHECK(mr_pairing_window_left_s(&w, 0) == 120 && mr_pairing_window_left_s(&w, 119001) == 1, "seconds left");
    CHECK(mr_pairing_window_left_s(&w, 120000) == 0, "no seconds left once closed");

    mr_pairing_window_open(&w, 3600000, 120000);  // `pair` an hour later
    CHECK(mr_pairing_window_is_open(&w, 3700000) && !mr_pairing_window_is_open(&w, 3720000), "reopened by pair");
    mr_pairing_window_close(&w);
    CHECK(!mr_pairing_window_is_open(&w, 3700000), "closed by hand (after a successful pairing)");

    // require_encryption, bonded, window_open
    CHECK(mr_pairing_accept_connection(true, true, false), "bonded central, window closed: kept");
    CHECK(mr_pairing_accept_connection(true, false, true), "unknown central, window open: kept to pair");
    CHECK(!mr_pairing_accept_connection(true, false, false), "unknown central, window closed: refused");
    CHECK(mr_pairing_accept_connection(false, false, false), "encryption off (development): everyone");

    CHECK(mr_pairing_allow_repeat(true) && !mr_pairing_allow_repeat(false), "re-pairing only in the window");

    printf("%s: pairing\n", failures ? "FAILED" : "ok");
    return failures ? 1 : 0;
}
