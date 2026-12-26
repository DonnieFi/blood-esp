#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
BUILD_DIR="$SCRIPT_DIR/build"

mkdir -p "$BUILD_DIR"

NOINLINE_KERNELS=(
    --noinline-fn crc32_compute
    --noinline-fn telemetry_parse_frames
    --noinline-fn dsp_fir_q15_kernel
    --noinline-fn mmio_gpio_burst_kernel
    --noinline-fn run_sm_pass
    --noinline-fn sm_stage1_classify
    --noinline-fn sm_stage2_cipher
    --noinline-fn sm_stage3_ecc_route
    --noinline-fn sm_stage4_compress_mac
    --noinline-fn fnv1a_compute
)

echo "=== Building Blood variant: blood_auto (Auto Hot-IRAM -O3 / Cold-Flash -Oz, sound pipeline) ==="
"$ROOT_DIR/tools/blood-esp" build "$ROOT_DIR" blood_bench.main \
    -o "$BUILD_DIR" --name blood_auto --tiering auto --opt O3 --opt-label auto \
    "${NOINLINE_KERNELS[@]}"

echo "=== Building Blood variant: blood_flash (Flash-only -O3, sound pipeline) ==="
"$ROOT_DIR/tools/blood-esp" build "$ROOT_DIR" blood_bench.main \
    -o "$BUILD_DIR" --name blood_flash --tiering flash --opt O3 --opt-label flash \
    "${NOINLINE_KERNELS[@]}"

echo "=== Building Blood variant: blood_oz (Flash -Oz, sound pipeline) ==="
"$ROOT_DIR/tools/blood-esp" build "$ROOT_DIR" blood_bench.main \
    -o "$BUILD_DIR" --name blood_oz --tiering flash --opt Oz --opt-label oz \
    "${NOINLINE_KERNELS[@]}"

echo "=== All 3 Blood variants built successfully ==="
ls -lh "$BUILD_DIR"/*.elf "$BUILD_DIR"/*.bin
