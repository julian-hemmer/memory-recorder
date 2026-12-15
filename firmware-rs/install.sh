#!/usr/bin/env bash
set -euo pipefail

QEMU_TAG="esp-develop-9.2.2-20261109"
QEMU_STAMP="esp_develop_9.2.2_20261109"
QEMU_HOME="${QEMU_HOME:-$HOME/.local/opt/esp-qemu}"
ESP_EXPORT_FILE="${ESP_EXPORT_FILE:-$HOME/export-esp.sh}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORKDIR=""

if [ -t 1 ]; then
    bold=$'\033[1m'; green=$'\033[32m'; yellow=$'\033[33m'; red=$'\033[31m'; reset=$'\033[0m'
else
    bold=""; green=""; yellow=""; red=""; reset=""
fi

step() { printf '\n%s==>%s %s%s%s\n' "$green" "$reset" "$bold" "$*" "$reset"; }
note() { printf '    %s\n' "$*"; }
warn() { printf '%s    %s%s\n' "$yellow" "$*" "$reset" >&2; }
die() { printf '%serror:%s %s\n' "$red" "$reset" "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }
cleanup() { [ -z "$WORKDIR" ] || rm -rf "$WORKDIR"; }
trap cleanup EXIT

qemu_asset() {
    case "$(uname -s)-$(uname -m)" in
        Linux-x86_64) echo "x86_64-linux-gnu fbc3bffa9fa71192847969a627a584aabe2e86d85bed4902a096ff06c2b8a815" ;;
        Linux-aarch64 | Linux-arm64) echo "aarch64-linux-gnu dad4a8f44b5649b1f110963d479a77edb0ad2484cde79403e3a19c50efdd5281" ;;
        Darwin-x86_64) echo "x86_64-apple-darwin f0d0e055fb4e190cc2c652f0591f74ea00e543acd7b88cde7e34d24f51f87d11" ;;
        Darwin-arm64) echo "aarch64-apple-darwin 35d0b68908c90697f997543e0c604d4462b46abff7c4bcb07ba513dcc300c792" ;;
        *) return 1 ;;
    esac
}

sha256_of() {
    if have sha256sum; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

install_system_packages() {
    step "System packages"
    case "$(uname -s)" in
        Linux)
            if have apt-get; then
                note "Debian/Ubuntu: build tools, ALSA headers (microphone), xz, curl"
                sudo apt-get update -qq
                sudo apt-get install -y build-essential pkg-config libasound2-dev xz-utils curl git ffmpeg \
                    libpixman-1-0 libgcrypt20 libsdl2-2.0-0 libslirp0
            elif have dnf; then
                note "Fedora/RHEL"
                sudo dnf install -y gcc gcc-c++ make pkgconf-pkg-config alsa-lib-devel xz curl git ffmpeg-free \
                    pixman libgcrypt SDL2 libslirp
            elif have pacman; then
                note "Arch"
                sudo pacman -S --needed --noconfirm base-devel pkgconf alsa-lib xz curl git ffmpeg \
                    pixman libgcrypt sdl2 libslirp
            elif have zypper; then
                note "openSUSE"
                sudo zypper install -y gcc make pkg-config alsa-devel xz curl git ffmpeg \
                    libpixman-1-0 libgcrypt20 libSDL2-2_0-0 libslirp0
            else
                warn "Unknown package manager. Install manually: a C compiler, pkg-config, ALSA development headers, xz, curl."
            fi
            ;;
        Darwin)
            if ! xcode-select -p >/dev/null 2>&1; then
                note "Installing the Xcode command line tools (a dialog will appear)"
                xcode-select --install || true
                die "Re-run ./install.sh once the command line tools are installed."
            fi
            have brew && brew install ffmpeg pixman libgcrypt sdl2 libslirp >/dev/null 2>&1 || warn "Homebrew not found: install pixman, libgcrypt, sdl2 and libslirp yourself (QEMU needs them)."
            ;;
        *) die "Unsupported OS $(uname -s). On Windows, use WSL2 with Ubuntu." ;;
    esac
}

install_rust() {
    step "Rust toolchain"
    if ! have rustup; then
        note "Installing rustup (https://rustup.rs)"
        curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
    fi
    [ -f "$HOME/.cargo/env" ] && . "$HOME/.cargo/env"
    rustup toolchain install stable --profile minimal >/dev/null
    note "$(rustc --version)"
}

install_esp_tools() {
    step "ESP32-S3 Rust toolchain (espup, espflash)"
    have espup || cargo install espup --locked
    have espflash || cargo install espflash --locked
    if ! rustup toolchain list | grep -q '^esp'; then
        note "Installing the Xtensa Rust toolchain, this downloads about 1 GB"
        espup install --targets esp32s3 --export-file "$ESP_EXPORT_FILE"
    else
        note "esp toolchain already installed"
    fi
    [ -f "$ESP_EXPORT_FILE" ] || die "espup did not create $ESP_EXPORT_FILE"
}

install_qemu() {
    step "Espressif QEMU ($QEMU_TAG)"
    local target="$QEMU_HOME/qemu/bin/qemu-system-xtensa"
    if [ -x "$target" ]; then
        note "already installed: $("$target" --version | head -1)"
        return
    fi
    local asset
    asset="$(qemu_asset)" || die "No prebuilt QEMU for $(uname -s)/$(uname -m)."
    local platform expected file url
    platform="${asset% *}"
    expected="${asset#* }"
    file="qemu-xtensa-softmmu-${QEMU_STAMP}-${platform}.tar.xz"
    url="https://github.com/espressif/qemu/releases/download/${QEMU_TAG}/${file}"
    WORKDIR="$(mktemp -d)"
    note "Downloading $file"
    curl -fL --progress-bar -o "$WORKDIR/$file" "$url"
    [ "$(sha256_of "$WORKDIR/$file")" = "$expected" ] || die "Checksum mismatch for $file, refusing to install it."
    note "Checksum verified"
    mkdir -p "$QEMU_HOME"
    tar -xJf "$WORKDIR/$file" -C "$QEMU_HOME"
    [ -x "$target" ] || die "QEMU binary not found after extraction."
    note "$("$target" --version | head -1)"
}

build_everything() {
    step "Building the host tool and the firmware image"
    (cd "$ROOT" && cargo build --release -p recorder-host)
    (cd "$ROOT" && bash scripts/build-image.sh)
}

check() {
    step "Environment check"
    "$ROOT/recorder" doctor || warn "The microphone check can fail on headless machines; the emulator works without it."
}

main() {
    install_system_packages
    install_rust
    install_esp_tools
    install_qemu
    build_everything
    check
    printf '\n%sAll set.%s Try:\n' "$bold" "$reset"
    note "./recorder emulate --source synth --seconds 5     # no microphone needed"
    note "./recorder emulate                                  # live microphone, Ctrl-C to stop"
}

main "$@"
