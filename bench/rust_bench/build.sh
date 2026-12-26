#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
RT_DIR="$ROOT_DIR/compiler/rt"
BUILD_DIR="$SCRIPT_DIR/build"

LLD_CMD=()
if command -v ld.lld >/dev/null 2>&1; then
    LLD_CMD=(ld.lld)
else
    HOST_TRIPLE="$(rustc -vV | awk '/^host:/ {print $2}')"
    RUST_LLD="$(rustc --print sysroot)/lib/rustlib/${HOST_TRIPLE}/bin/rust-lld"
    if [[ -x "$RUST_LLD" ]]; then
        LLD_CMD=("$RUST_LLD" -flavor gnu)
    fi
fi
if [[ ${#LLD_CMD[@]} -eq 0 ]]; then
    echo "ERROR: neither ld.lld nor rust-lld found" >&2
    exit 1
fi

ESPTOOL="$(command -v esptool || command -v esptool.py || true)"
if [[ -z "$ESPTOOL" ]]; then
    echo "ERROR: esptool not found in PATH" >&2
    exit 1
fi

mkdir -p "$BUILD_DIR"

TARGET_FLAGS=(
    --target=riscv32-unknown-none-elf
    -march=rv32imac_zicsr_zifencei
    -mabi=ilp32
    -ffreestanding
    -ffunction-sections
    -fdata-sections
    -I"$RT_DIR"
)

# Compile shared ESP32-C6 bare-metal runtime (identical to C++ and Blood)
clang "${TARGET_FLAGS[@]}" -c "$RT_DIR/start.S" -o "$BUILD_DIR/start.o"
clang "${TARGET_FLAGS[@]}" -O3 -c "$RT_DIR/esp_intrinsics.c" -o "$BUILD_DIR/esp_intrinsics.o"
clang "${TARGET_FLAGS[@]}" -O2 -c "$RT_DIR/blood_rt_embedded.c" -o "$BUILD_DIR/blood_rt_embedded.o"

build_variant() {
    local name="$1"
    local profile="$2"
    local cargo_dir="$3"
    local align_loops="$4"
    shift 4
    local extra_cargo=("$@")

    echo "=== Building Rust variant: $name (profile=$profile, align_loops=$align_loops, args=${extra_cargo[*]:-none}) ==="
    (
        cd "$SCRIPT_DIR"
        if [[ "$align_loops" == "yes" ]]; then
            RUSTFLAGS="-C llvm-args=-align-loops=4" cargo build --target riscv32imac-unknown-none-elf --profile "$profile" "${extra_cargo[@]}"
        else
            RUSTFLAGS="" cargo build --target riscv32imac-unknown-none-elf --profile "$profile" "${extra_cargo[@]}"
        fi
    )

    local staticlib="$SCRIPT_DIR/target/riscv32imac-unknown-none-elf/${cargo_dir}/librust_bench.a"
    if [[ ! -f "$staticlib" ]]; then
        echo "ERROR: Expected staticlib not found at $staticlib" >&2
        exit 1
    fi

    "${LLD_CMD[@]}" \
        -T "$RT_DIR/esp32c6.ld" \
        --gc-sections \
        -Map="$BUILD_DIR/${name}.map" \
        "$BUILD_DIR/start.o" \
        "$staticlib" \
        "$BUILD_DIR/esp_intrinsics.o" \
        "$BUILD_DIR/blood_rt_embedded.o" \
        -o "$BUILD_DIR/${name}.elf"

    "$ESPTOOL" --chip esp32c6 elf2image \
        --flash-mode dio --flash-freq 80m --flash-size 16MB \
        -o "$BUILD_DIR/${name}.bin" \
        "$BUILD_DIR/${name}.elf"

    echo "--- llvm-size -A $name.elf ---"
    llvm-size -A "$BUILD_DIR/${name}.elf"
}

build_variant "rust_o3"       "release"   "release"   "no"
build_variant "rust_oz"       "release-z" "release-z" "no"  --features opt-oz
build_variant "rust_opt_o3"   "release"   "release"   "yes" --features opt-safe
build_variant "rust_opt_iram" "release"   "release"   "yes" --features "opt-safe,iram-hot"

echo "=== All 4 Rust variants built successfully ==="
ls -lh "$BUILD_DIR"/*.elf "$BUILD_DIR"/*.bin
