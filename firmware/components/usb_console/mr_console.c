#include "mr_console.h"

#include <ctype.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "driver/usb_serial_jtag.h"
#include "driver/usb_serial_jtag_vfs.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mr_ble.h"
#include "mr_capture.h"
#include "mr_chunkstore.h"
#include "mr_dumpfmt.h"
#include "sdkconfig.h"

static const char *TAG = "console";

static char s_line[MR_DUMP_LINE_MAX];
static int16_t s_frame[MR_DUMP_FRAME_SAMPLES];
static size_t s_window;  // samples held by the current dump, 0 = none

static void put(const char *text, size_t len) {
    if (len) {
        fwrite(text, 1, len, stdout);
        fflush(stdout);
    }
}

static void err_line(const char *msg) {
    int len = snprintf(s_line, sizeof s_line, "MRDUMP ERR %s\n", msg);
    put(s_line, len > 0 ? (size_t)len : 0);
}

static uint32_t frame_count(size_t samples) {
    return (uint32_t)((samples + MR_DUMP_FRAME_SAMPLES - 1) / MR_DUMP_FRAME_SAMPLES);
}

// Sends frame `index` of the held window; chains its bytes onto *total when given.
static bool send_frame(uint32_t index, uint32_t *total) {
    size_t off = (size_t)index * MR_DUMP_FRAME_SAMPLES;
    size_t n = mr_capture_read_frozen(off, s_frame, MR_DUMP_FRAME_SAMPLES);
    if (n == 0) {
        return false;
    }
    put(s_line, mr_dump_frame_line(s_line, sizeof s_line, index, s_frame, n, total));
    return true;
}

static void end_dump(void) {
    s_window = 0;
    mr_capture_resume();
    esp_log_level_set("*", CONFIG_LOG_DEFAULT_LEVEL);
}

static void cmd_dump(const char *arg) {
    if (CONFIG_MR_DUMP_RING_S == 0) {
        err_line("dump disabled (CONFIG_MR_DUMP_RING_S = 0)");
        return;
    }
    int seconds = *arg ? atoi(arg) : CONFIG_MR_DUMP_RING_S;
    if (seconds <= 0 || seconds > CONFIG_MR_DUMP_RING_S) {
        char msg[48];
        snprintf(msg, sizeof msg, "seconds must be 1..%d", CONFIG_MR_DUMP_RING_S);
        err_line(msg);
        return;
    }
    esp_log_level_set("*", ESP_LOG_NONE);  // nothing else on the port until `resume`
    s_window = mr_capture_freeze((size_t)seconds * MR_CAPTURE_RATE_HZ);
    if (s_window == 0) {
        end_dump();
        err_line("no audio recorded yet");
        return;
    }
    uint32_t frames = frame_count(s_window);
    put(s_line, mr_dump_begin_line(s_line, sizeof s_line, MR_CAPTURE_RATE_HZ, (uint32_t)s_window, frames));
    uint32_t total = 0;
    for (uint32_t i = 0; i < frames; i++) {
        if (!send_frame(i, &total)) {
            end_dump();
            err_line("hold expired during the dump");
            return;
        }
    }
    put(s_line, mr_dump_end_line(s_line, sizeof s_line, frames, total));
}

static void cmd_frame(const char *arg) {
    long index = strtol(arg, NULL, 10);
    if (s_window == 0 || index < 0 || (uint32_t)index >= frame_count(s_window) || !send_frame((uint32_t)index, NULL)) {
        err_line("no such frame (run dump first)");
    }
}

static void cmd_chunks(void) {
    mr_chunkbuf_status_t st;
    mr_chunkstore_status(&st);
    if (st.ready_chunks == 0) {
        printf("buffer empty, capacity %u chunks, dropped %" PRIu32 "\n", st.capacity_chunks, st.dropped_chunks);
    } else {
        printf("buffer %u/%u chunks: seq %" PRIu32 "..%" PRIu32 ", dropped %" PRIu32 "\n", st.ready_chunks,
               st.capacity_chunks, st.oldest_seq, st.newest_seq, st.dropped_chunks);
    }
}

// As the relay's ACK, to test the buffer without BLE. `ack all` frees everything.
static void cmd_ack(const char *arg) {
    if (strcmp(arg, "all") == 0) {
        uint32_t seq, len, n = 0;
        while (mr_chunkstore_find_from(0, &seq, &len) && mr_chunkstore_ack(seq)) {
            n++;
        }
        printf("acked %" PRIu32 " chunks\n", n);
    } else if (*arg) {
        uint32_t seq = (uint32_t)strtoul(arg, NULL, 10);
        printf("ack %" PRIu32 ": %s\n", seq, mr_chunkstore_ack(seq) ? "OK" : "NOT_FOUND");
    } else {
        printf("usage: ack <seq> | ack all\n");
    }
}

static void cmd_pair(void) {
    mr_ble_open_pairing_window();
    printf("pairing window open for %" PRIu32 " s: pair from the relay now\n", mr_ble_pairing_window_left_s());
}

static void cmd_bonds(void) {
    uint8_t addrs[8][6];
    int n = mr_ble_bonded_peers(addrs, 8);
    printf("%d bonded central(s)\n", n);
    for (int i = 0; i < n && i < 8; i++) {
        const uint8_t *a = addrs[i];
        printf("  %02X:%02X:%02X:%02X:%02X:%02X\n", a[5], a[4], a[3], a[2], a[1], a[0]);
    }
    uint32_t left = mr_ble_pairing_window_left_s();
    printf("pairing window: %s", left ? "open, " : "closed\n");
    if (left) {
        printf("%" PRIu32 " s left\n", left);
    }
}

static void cmd_unpair(const char *arg) {
    if (strcmp(arg, "all") != 0) {
        printf("usage: unpair all   (forgets every bonded relay; they must pair again)\n");
        return;
    }
    printf("%s\n", mr_ble_clear_bonds() == ESP_OK ? "all bonds cleared" : "clearing bonds failed");
}

static void cmd_gain(const char *arg) {
    if (*arg) {
        int db = atoi(arg);
        if (db < 0 || db > 48) {
            printf("gain must be 0..48 dB\n");
            return;
        }
        mr_capture_set_gain_db(db);
    }
    printf("gain %d dB\n", mr_capture_gain_db());
}

static void cmd_help(void) {
    printf(
        "commands:\n"
        "  gain [dB]       show or set the microphone gain (0..48, default %d)\n"
        "  pair            open the BLE pairing window (new relays may pair)\n"
        "  bonds           list bonded relays and the pairing window\n"
        "  unpair all      forget every bonded relay\n"
        "  chunks          chunk buffer: waiting chunks, capacity, dropped\n"
        "  ack <seq>|all   free chunks as the relay's ACK would\n"
        "  dump [seconds]  print the most recent audio as MRDUMP lines (use tools/serial_dump.py)\n"
        "  frame <i>       print frame i of the current dump again\n"
        "  resume          end the dump: record to the ring again, logs back on\n",
        CONFIG_MR_MIC_GAIN_DB);
}

static void run(char *line) {
    while (isspace((unsigned char)*line)) {
        line++;
    }
    char *arg = line;
    while (*arg && !isspace((unsigned char)*arg)) {
        arg++;
    }
    if (*arg) {
        *arg++ = '\0';
        while (isspace((unsigned char)*arg)) {
            arg++;
        }
    }
    if (*line == '\0') {
        return;
    } else if (strcmp(line, "dump") == 0) {
        cmd_dump(arg);
    } else if (strcmp(line, "frame") == 0) {
        cmd_frame(arg);
    } else if (strcmp(line, "resume") == 0) {
        end_dump();
    } else if (strcmp(line, "pair") == 0) {
        cmd_pair();
    } else if (strcmp(line, "bonds") == 0) {
        cmd_bonds();
    } else if (strcmp(line, "unpair") == 0) {
        cmd_unpair(arg);
    } else if (strcmp(line, "chunks") == 0) {
        cmd_chunks();
    } else if (strcmp(line, "ack") == 0) {
        cmd_ack(arg);
    } else if (strcmp(line, "gain") == 0) {
        cmd_gain(arg);
    } else if (strcmp(line, "help") == 0) {
        cmd_help();
    } else {
        printf("unknown command '%s', try help\n", line);
    }
}

static void console_task(void *arg) {
    static char buf[64];
    size_t len = 0;
    for (;;) {
        int c = fgetc(stdin);
        if (c == EOF) {
            clearerr(stdin);
            vTaskDelay(pdMS_TO_TICKS(10));
        } else if (c == '\r' || c == '\n') {
            buf[len] = '\0';
            run(buf);
            len = 0;
        } else if (len < sizeof buf - 1) {
            buf[len++] = (char)c;
        }
    }
}

esp_err_t mr_console_start(void) {
    // Blocking reads and writes through the driver; a bigger TX buffer speeds up the dump.
    usb_serial_jtag_driver_config_t cfg = USB_SERIAL_JTAG_DRIVER_CONFIG_DEFAULT();
    cfg.tx_buffer_size = 4096;
    cfg.rx_buffer_size = 512;
    esp_err_t err = usb_serial_jtag_driver_install(&cfg);
    if (err != ESP_OK) {
        return err;
    }
    usb_serial_jtag_vfs_use_driver();
    setvbuf(stdin, NULL, _IONBF, 0);
    if (xTaskCreatePinnedToCore(console_task, "console", 4096, NULL, 5, NULL, 0) != pdPASS) {
        return ESP_ERR_NO_MEM;
    }
    ESP_LOGI(TAG, "type 'help' for commands");
    return ESP_OK;
}
