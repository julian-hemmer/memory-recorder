# Host tests for the pure-C components: make -C firmware/test_host test
CC ?= gcc
CFLAGS ?= -O2 -Wall -Wextra -Werror -std=c11 -D_DEFAULT_SOURCE
PYTHON ?= python3
BUILD := build
C := ../components
ADPCM := $(C)/adpcm
DUMPFMT_SRC := $(C)/dumpfmt/mr_dumpfmt.c $(C)/crc32/mr_crc32.c
DUMPFMT_INC := -I$(C)/dumpfmt/include -I$(C)/crc32/include
CHUNKER_SRC := $(C)/chunker/mr_chunker.c $(ADPCM)/ima_adpcm.c $(C)/crc32/mr_crc32.c
CHUNKER_INC := -I$(C)/chunker/include -I$(ADPCM)/include -I$(C)/crc32/include

TESTS := $(BUILD)/test_adpcm $(BUILD)/test_dsp $(BUILD)/test_pcm_ring $(BUILD)/test_dumpfmt $(BUILD)/test_chunker $(BUILD)/test_chunkbuf $(BUILD)/test_pairing

.PHONY: test clean
test: $(TESTS) $(BUILD)/encode_stdin $(BUILD)/dump_stdin $(BUILD)/chunk_stdin $(BUILD)/pin_sim
	@set -e; for t in $(TESTS); do $$t; done
	$(PYTHON) test_dump_roundtrip.py $(BUILD)/dump_stdin

$(BUILD)/test_adpcm: test_adpcm.c adpcm_ref.h $(ADPCM)/ima_adpcm.c $(ADPCM)/include/ima_adpcm.h | $(BUILD)
	$(CC) $(CFLAGS) -I$(ADPCM)/include $(ADPCM)/ima_adpcm.c test_adpcm.c -lm -o $@

$(BUILD)/encode_stdin: encode_stdin.c $(ADPCM)/ima_adpcm.c | $(BUILD)
	$(CC) $(CFLAGS) -I$(ADPCM)/include $(ADPCM)/ima_adpcm.c encode_stdin.c -o $@

$(BUILD)/test_dsp: test_dsp.c test_util.h $(C)/dsp/mr_dsp.c $(C)/dsp/include/mr_dsp.h | $(BUILD)
	$(CC) $(CFLAGS) -I$(C)/dsp/include $(C)/dsp/mr_dsp.c test_dsp.c -lm -o $@

$(BUILD)/test_pcm_ring: test_pcm_ring.c test_util.h $(C)/pcm_ring/mr_pcm_ring.c $(C)/pcm_ring/include/mr_pcm_ring.h | $(BUILD)
	$(CC) $(CFLAGS) -I$(C)/pcm_ring/include $(C)/pcm_ring/mr_pcm_ring.c test_pcm_ring.c -o $@

$(BUILD)/test_dumpfmt: test_dumpfmt.c test_util.h $(DUMPFMT_SRC) $(C)/dumpfmt/include/mr_dumpfmt.h | $(BUILD)
	$(CC) $(CFLAGS) $(DUMPFMT_INC) $(DUMPFMT_SRC) test_dumpfmt.c -o $@

$(BUILD)/dump_stdin: dump_stdin.c $(DUMPFMT_SRC) $(C)/dumpfmt/include/mr_dumpfmt.h | $(BUILD)
	$(CC) $(CFLAGS) $(DUMPFMT_INC) $(DUMPFMT_SRC) dump_stdin.c -o $@

$(BUILD)/test_chunker: test_chunker.c test_util.h adpcm_ref.h $(CHUNKER_SRC) $(C)/chunker/include/mr_chunker.h | $(BUILD)
	$(CC) $(CFLAGS) $(CHUNKER_INC) $(CHUNKER_SRC) test_chunker.c -lm -o $@

$(BUILD)/test_chunkbuf: test_chunkbuf.c test_util.h $(C)/chunkbuf/mr_chunkbuf.c $(C)/chunkbuf/include/mr_chunkbuf.h $(CHUNKER_SRC) | $(BUILD)
	$(CC) $(CFLAGS) $(CHUNKER_INC) -I$(C)/chunkbuf/include $(C)/chunkbuf/mr_chunkbuf.c $(CHUNKER_SRC) test_chunkbuf.c -o $@

$(BUILD)/test_pairing: test_pairing.c test_util.h $(C)/ble_proto/mr_pairing.c $(C)/ble_proto/include/mr_pairing.h | $(BUILD)
	$(CC) $(CFLAGS) -I$(C)/ble_proto/include $(C)/ble_proto/mr_pairing.c test_pairing.c -o $@

PIN_SIM_SRC := $(C)/ble_proto/mr_proto.c $(C)/chunkbuf/mr_chunkbuf.c $(CHUNKER_SRC)
PIN_SIM_INC := -I$(C)/ble_proto/include -I$(C)/chunkbuf/include $(CHUNKER_INC)

$(BUILD)/pin_sim: pin_sim.c $(PIN_SIM_SRC) | $(BUILD)
	$(CC) $(CFLAGS) $(PIN_SIM_INC) $(PIN_SIM_SRC) pin_sim.c -o $@

$(BUILD)/chunk_stdin: chunk_stdin.c $(CHUNKER_SRC) $(C)/chunker/include/mr_chunker.h | $(BUILD)
	$(CC) $(CFLAGS) $(CHUNKER_INC) $(CHUNKER_SRC) chunk_stdin.c -o $@

$(BUILD):
	mkdir -p $@

clean:
	rm -rf $(BUILD)
