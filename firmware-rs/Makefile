.DEFAULT_GOAL := help
SHELL := /bin/bash

.PHONY: help install image doctor demo mic test lint fmt clean

help:
	@echo "install   one-time setup: Rust, ESP toolchain, QEMU, build"
	@echo "image     rebuild the firmware flash image"
	@echo "doctor    check the emulation environment"
	@echo "demo      5 s of synthetic audio through the emulated ESP32-S3"
	@echo "mic       stream the PC microphone through the emulated ESP32-S3 (Ctrl-C to stop)"
	@echo "test      unit tests, reference-decoder check, emulator tests"
	@echo "lint      rustfmt and clippy"
	@echo "clean     remove build outputs"

install:
	./install.sh

image:
	bash scripts/build-image.sh

doctor:
	./recorder doctor

demo: image
	./recorder emulate --source synth --seconds 5 --min-snr 20

mic: image
	./recorder emulate

test: image
	cargo test --workspace
	(cd crates/recorder-fw && . "$${ESP_EXPORT_FILE:-$$HOME/export-esp.sh}" && cargo build --release)

lint:
	cargo fmt --all -- --check
	cargo clippy --workspace --all-targets -- -D warnings

fmt:
	cargo fmt --all

clean:
	cargo clean
	rm -rf build crates/recorder-fw/target
