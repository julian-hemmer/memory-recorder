#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
firmware="$root/crates/recorder-fw"
out="$root/build"
flash_bytes=$((8 * 1024 * 1024))
export_file="${ESP_EXPORT_FILE:-$HOME/export-esp.sh}"

if [ -f "$export_file" ]; then
    . "$export_file"
fi

mkdir -p "$out"
(cd "$firmware" && cargo build --release)

elf="$firmware/target/xtensa-esp32s3-none-elf/release/recorder-fw"
image="$out/recorder-fw.bin"

espflash save-image \
    --chip esp32s3 \
    --merge \
    --flash-size 8mb \
    --skip-padding \
    "$elf" "$image" >/dev/null

size=$(wc -c <"$image")
if [ "$size" -gt "$flash_bytes" ]; then
    echo "image is larger than the 8 MB flash" >&2
    exit 1
fi
head -c $((flash_bytes - size)) /dev/zero | tr '\0' '\377' >>"$image"

echo "image ready: $image"
