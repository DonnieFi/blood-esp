#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
RT_DIR="$ROOT_DIR/compiler/rt"
BUILD_DIR="$SCRIPT_DIR/build"

LLD_CMD=()
if command -v ld.lld >/dev/null 2>&1; then
    LLD_CMD=(ld.lld)
elif command -v rustc >/dev/null 2>&1; then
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

CODEGEN_FLAGS=(
    --target=riscv32-unknown-none-elf
    -march=rv32imac_zicsr_zifencei
    -mabi=ilp32
    -ffreestanding
    -ffunction-sections
    -fdata-sections
)

TARGET_FLAGS=(
    "${CODEGEN_FLAGS[@]}"
    -I"$RT_DIR"
)

# Assemble startup & compile shared runtime object (non-LTO for memcpy/memset/appdesc)
clang "${TARGET_FLAGS[@]}" -c "$RT_DIR/start.S" -o "$BUILD_DIR/start.o"
clang "${TARGET_FLAGS[@]}" -O2 -c "$RT_DIR/blood_rt_embedded.c" -o "$BUILD_DIR/blood_rt_embedded.o"

build_variant() {
    local name="$1"
    local opt_flag="$2"
    local opt_label="$3"
    local align_loops="$4"
    shift 4
    local extra_defs=("$@")

    echo "=== Building C++20 variant: $name ($opt_flag, label=$opt_label, align_loops=$align_loops) ==="

    local fe_tune_args=()
    local be_tune_args=()
    if [[ "$align_loops" == "yes" ]]; then
        fe_tune_args=(-mtune=sifive-e31 -falign-functions=4)
        be_tune_args=(-mtune=sifive-e31 -falign-loops=4 -falign-functions=4 -mllvm -enable-post-misched)
    fi

    # Compile C++20 benchmark + hardware intrinsics to LLVM bitcode for Full-LTO
    clang++ "${TARGET_FLAGS[@]}" "${fe_tune_args[@]}" -std=c++20 -fno-exceptions -fno-rtti \
        "$opt_flag" -emit-llvm -c \
        -DBENCH_OPT_LABEL="\"$opt_label\"" \
        "${extra_defs[@]}" \
        "$SCRIPT_DIR/bench_main.cpp" \
        -o "$BUILD_DIR/${name}_main.bc"

    clang "${TARGET_FLAGS[@]}" "${fe_tune_args[@]}" "$opt_flag" -emit-llvm -c \
        "$RT_DIR/esp_intrinsics.c" \
        -o "$BUILD_DIR/${name}_intrinsics.bc"

    # Full-LTO via llvm-link + clang LTO codegen
    llvm-link "$BUILD_DIR/${name}_main.bc" "$BUILD_DIR/${name}_intrinsics.bc" \
        -o "$BUILD_DIR/${name}_linked.bc"

    clang "${CODEGEN_FLAGS[@]}" "$opt_flag" "${be_tune_args[@]}" -c \
        "$BUILD_DIR/${name}_linked.bc" \
        -o "$BUILD_DIR/${name}_lto.o"

    # Link with shared ESP32-C6 linker script
    "${LLD_CMD[@]}" \
        -T "$RT_DIR/esp32c6.ld" \
        --gc-sections \
        -Map="$BUILD_DIR/${name}.map" \
        "$BUILD_DIR/start.o" \
        "$BUILD_DIR/${name}_lto.o" \
        "$BUILD_DIR/blood_rt_embedded.o" \
        -o "$BUILD_DIR/${name}.elf"

    # Convert ELF to flashable ESP32-C6 image (NO serial/flashing!)
    "$ESPTOOL" --chip esp32c6 elf2image \
        --flash-mode dio --flash-freq 80m --flash-size 16MB \
        -o "$BUILD_DIR/${name}.bin" \
        "$BUILD_DIR/${name}.elf"

    echo "--- llvm-size -A $name.elf ---"
    llvm-size -A "$BUILD_DIR/${name}.elf"
}

build_variant "cpp_o3"               "-O3" "O3"               "no"
build_variant "cpp_oz"               "-Oz" "Oz"               "no"
build_variant "cpp_o3_iram"          "-O3" "O3_iram"          "no"  -DIRAM_HOT
build_variant "cpp_o3_restrict_iram" "-O3" "O3_restrict_iram" "yes" -DIRAM_HOT -DUSE_RESTRICT

echo "=== All 4 C++20 variants built successfully ==="
ls -lh "$BUILD_DIR"/*.elf "$BUILD_DIR"/*.bin
