# Host tests for the pure-C components: make -C firmware/test_host test
CC ?= gcc
CFLAGS ?= -O2 -Wall -Wextra -Werror -std=c11 -D_DEFAULT_SOURCE
BUILD := build
ADPCM := ../components/adpcm

.PHONY: test clean
test: $(BUILD)/test_adpcm $(BUILD)/encode_stdin
	$(BUILD)/test_adpcm

$(BUILD)/test_adpcm: test_adpcm.c $(ADPCM)/ima_adpcm.c $(ADPCM)/include/ima_adpcm.h | $(BUILD)
	$(CC) $(CFLAGS) -I$(ADPCM)/include $(ADPCM)/ima_adpcm.c test_adpcm.c -lm -o $@

$(BUILD)/encode_stdin: encode_stdin.c $(ADPCM)/ima_adpcm.c | $(BUILD)
	$(CC) $(CFLAGS) -I$(ADPCM)/include $(ADPCM)/ima_adpcm.c encode_stdin.c -o $@

$(BUILD):
	mkdir -p $@

clean:
	rm -rf $(BUILD)
