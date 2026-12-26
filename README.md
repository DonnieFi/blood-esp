# blood-esp

Bare-metal ESP32-C6 (RISC-V RV32IMAC) toolchain, Peripheral Access Crate, HAL, and hardware benchmarks for [Blood](https://github.com/anomalyco/blood).

Firmware runs bare-metal without ESP-IDF or FreeRTOS (loaded by the board's existing ESP32-C6 second-stage bootloader at `0x0`) and builds with stock Blood `0.0.23` or `0.0.24` (no compiler fork required). The build pipeline compiles Blood through its normal frontend, ownership checker, linear-type verifier, and BIR static prover, then retargets the 32-bit freestanding LLVM IR to `riscv32-unknown-none-elf` with full LTO, ABI/intrinsic verification, and automatic Hot-IRAM (`-O3`) / Cold-Flash (`-Oz`) placement.

## Packages and tools

- [`pac/esp32c6`](pac/esp32c6): Generated ESP32-C6 register addresses, bitmasks, and shifts across 17 peripheral modules (12,769 `u32` constants, `caps: []`), plus [`pac/esp32c6_gen.py`](pac/esp32c6_gen.py) for Espressif headers and CMSIS-SVD files.
- [`hal/esp_hal`](hal/esp_hal): Pure-Blood bare-metal HAL with refinement-typed `Pin` (`<= 30`) and GDMA `Channel` (`<= 2`), `linear` `DmaTransfer` lifecycle handles, GPIO, open-drain I2C, UART, SYSTIMER/cycle counter, SPI2, GDMA, and an in-memory `SimBus` layer for host tests.
- [`compiler/ir_pipeline`](compiler/ir_pipeline): Blood IR to RV32IMAC full-LTO retargeter (`retarget_rv32.py`) with automatic Hot-IRAM / Cold-Flash tiering, call-graph hot propagation, and C-ABI/Wasm-intrinsic validation.
- [`compiler/rt`](compiler/rt): Bare-metal ESP32-C6 startup (`start.S`), linker script (`esp32c6.ld`, reserving separate 8 KB `.dram0.heap` and 8 KB `.dram0.arena` pools), minimal freestanding runtime (`blood_rt_embedded.c`, 0 B `.data`/`.bss` when unused), and LTO-inlined MMIO/CSR intrinsics (`esp_intrinsics.c`).
- [`tools/blood-esp`](tools/blood-esp): CLI wrapper for `doctor`, `build`, `flash`, `monitor`, `run`, `size`, and `asm`.
- [`examples/`](examples/): Runnable ESP32-C6 firmware (`blinky`, `linear_dma_sensor`, `iram_hot_cold`, and `blood_liquid`).
- [`bench/`](bench/): Reproducible hardware-in-the-loop benchmark suite comparing Blood, `no_std` Safe Rust, and C++20 on physical ESP32-C6 silicon.

## Example

A pure-Blood GPIO + GDMA cycle using `esp_hal`. `esp_hal.Hardware` inlines down to single RV32C `sw`/`lw`/`csrr` instructions on chip, while `esp_hal.SimBus` runs the same function on Linux under `blood test`:

```blood
pub fn sensor_cycle(pin: esp_hal.gpio.Pin, ch: esp_hal.dma.Channel) -> u32 needs { esp_hal.EspBus } {
    esp_hal.gpio.set_high(pin)
    let tx = esp_hal.dma.start_spi_tx(ch, 0x4080_2000, 64)
    let receipt = esp_hal.dma.wait_complete(move tx)
    esp_hal.gpio.set_low(pin)
    receipt.bytes_requested
}

pub fn main() -> u8 {
    provide { esp_hal.Hardware } {
        let _ = sensor_cycle(8, 0)
        0
    }
}

@budget(max_heap_allocs: 0)
priv fn check_zero_heap() -> u32 needs { esp_hal.EspBus } {
    sensor_cycle(8, 0)
}

test "zero-heap sensor cycle" {
    provide { esp_hal.SimBus } {
        assert check_zero_heap() == 64
    }
}
```

Forgetting `tx` without calling `wait_complete(move tx)` or `cancel(move tx)` fails at compile time (`linear_not_consumed`). `DmaTransfer` enforces handle lifecycle consumption rather than exclusive buffer/channel borrowing.

## Requirements

- [Blood](https://github.com/anomalyco/blood) `0.0.23` or `0.0.24`
- Clang and LLVM tools (`clang`, `llvm-link`, `llvm-dis`, `opt`, `llc`, `llvm-size`, `llvm-objdump`) with the RISC-V backend enabled
- `ld.lld` or `rust-lld`
- `esptool` (for generating flashable `.bin` images and flashing) and Python 3.10+

## Usage

Check dependencies and run all host tests (PAC, `SimBus` HAL, `@budget` zero-heap checks, fluid physics, and benchmark checksums):

```sh
./tools/blood-esp doctor
blood test
python3 compiler/ir_pipeline/test_retarget.py
```

Build, inspect, and flash an example to an ESP32-C6 (an explicit `--port` is required as a safety guard on multi-board setups):

```sh
./tools/blood-esp build . linear_dma_sensor.main -o build/linear_dma_sensor --name linear_dma_sensor
./tools/blood-esp size build/linear_dma_sensor/linear_dma_sensor.elf
./tools/blood-esp run . linear_dma_sensor.main \
    -o build/linear_dma_sensor --name linear_dma_sensor \
    --port /dev/serial/by-id/<YOUR-ESP32-C6-PORT> \
    --stop-marker "=== HAL_DEMO_OK ==="
```

## Examples

- [`examples/blinky`](examples/blinky): Minimal bare-metal firmware (`1,548 B` Flash `.text`, `820 B` IRAM `.text`, `0 B` static `.data`/`.bss`) running FNV-1a and a 2,000-write MMIO toggle burst.
- [`examples/linear_dma_sensor`](examples/linear_dma_sensor): Pure-Blood `esp_hal` GPIO, SYSTIMER, UART, and `linear` GDMA lifecycle demo with host `SimBus` tests.
- [`examples/iram_hot_cold`](examples/iram_hot_cold): A/B comparison of XIP Flash cache-miss latency vs. automatic Hot-IRAM placement using `Cache_Invalidate_ICache_Items`.
- [`examples/blood_liquid`](examples/blood_liquid): Interactive FLIP fluid simulation running at a 100 Hz physics target (~99–100 FPS) on a 128x64 I2C OLED (`SSD1306`/`SSD1315`) and `MMA8452Q` 3-axis accelerometer (`1,354` particles in `1x1` mode, `453` in `2x2` mode, `0` `unsafe`, `0` heap allocs, `0 B` static `.data`/`.bss`, `0` divisions and `0` traps across all 6 FLIP physics IRAM kernels).
  - Wiring: shared I2C on `GPIO6` (SDA) and `GPIO7` (SCL) at `3V3`/`GND` (swapped SDA/SCL on the accelerometer is auto-detected); buttons `K1`–`K4` on `GPIO4` (toggle `1x1`/`2x2`), `GPIO5` (re-form/melt), `GPIO1` (cycle orientation), and `GPIO0` (FPS HUD).

```sh
./tools/blood-esp run . blood_liquid.main \
    -o build/blood_liquid --name blood_liquid --tiering auto --opt O3 \
    --port /dev/serial/by-id/<YOUR-ESP32-C6-PORT> --timeout 10
```

## Benchmarks

Comparison of Blood (`0.0.24` + `blood-esp`, sound default pipeline without experimental Compact-32), Safe `no_std` Rust (`rustc 1.99.0`, `#[forbid(unsafe_code)]` on all compute bodies, fat LTO — both baseline and idiomatic bounds-elided `opt-safe` + manual `.iram1.text`), and C++20 (`clang++ 23.1.8`, `-flto -fno-exceptions -fno-rtti` — both idiomatic and `__restrict__` + manual `.iram1.text`) on an ESP32-C6 (QFN40, rev v0.2, 160 MHz HP core, DIO 80 MHz Flash). All 11 binaries share the same `compiler/rt/` startup, PLL setup, linker script, and `CSR_PCCR_MACHINE` cycle counter, measured as the median of 3 hardware resets with bit-for-bit verified checksums. Full 11-variant tables, `-Oz` numbers, ELF hashes, and raw logs are in [`results/esp32c6-hardware-report.md`](results/esp32c6-hardware-report.md).

| Workload (160 MHz cycles, lower is better) | Blood `auto` (`-O3` IRAM / `-Oz` Flash) | Blood `flash` (`-O3`) | Rust Safe (`-O3`) | Rust Safe Opt (`-O3` IRAM) | C++20 (`-O3`) | C++20 Tuned (`__restrict__` IRAM) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `crc32_slice` (10x4 KB) | **450,846** | 452,970 | 493,516 | 453,650 | 451,972 | 453,678 |
| `telemetry_parse` (20x64 frames) | 184,984 | 190,360 | 299,374 | 166,478 | **149,411** | 153,132 |
| `dsp_fir_q15` (10x512x16 taps) | **323,506** | 327,580 | 470,768 | 325,464 | 355,760 | 331,555 |
| `mmio_gpio_burst` (10k writes) | 360,113 | 360,226 | 360,377 | 360,127 | 360,079 | **360,066** |
| `sm_warm` (10x128 pkts) | 429,702 | 433,648 | 436,614 | 434,339 | **419,075** | 421,969 |
| `fnv1a_4k` (20x4 KB) | **491,900** | 493,104 | 657,304 | 575,097 | 574,368 | 492,979 |
| **Steady-state geomean** (Blood `auto` speedup) | 1.000x | 1.009x | 1.232x | 1.012x | 1.002x | 0.971x |
| `sm_cold` (post I-cache inv, Flash vs. IRAM) | 44,555 | 80,144 | 80,720 | 44,756 | 78,006 | **43,469** |
| Total code / `.rodata` | 12,936 / **800 B** | 12,672 / **800 B** | 12,244 / 1,856 B | 11,324 / 1,872 B | **11,052** / 1,712 B | 11,684 / 1,712 B |
| Kernel bounds-check calls | **0** | **0** | 26 | **0** | 0 *(unchecked)* | 0 *(unchecked)* |

Across the 6 steady-state warm workloads, Blood `auto` runs 1.232x faster than baseline Safe Rust, 1.012x faster than bounds-elided Safe Rust in IRAM, and within 2.9% of hand-tuned `__restrict__` C++20 in IRAM (winning `crc32_slice`, `dsp_fir_q15`, and `fnv1a_4k`, while trailing on `telemetry_parse` where Clang coalesces unaligned loads). On `sm_cold`, automatic Hot-IRAM placement matches manual IRAM placement in Rust and C++ (~1.75–1.81x faster than Flash). Because stock Blood's `wasm32` target still carries 64-bit slice lengths, Blood kernels bound lengths with `requires len <= 0xFFFF_FFFF` and iterate with `u32` counters (avoiding the ~1.9–2.1x 64-bit induction tax on raw `u64` byte loops without unsound IR rewrites). Re-run the full suite on hardware with:

```sh
bash bench/blood_bench/build.sh && bash bench/rust_bench/build.sh && bash bench/cpp_bench/build.sh
python3 bench/run_benchmarks.py --port <PORT> --runs 3
python3 bench/generate_report.py
```

## Upstream compiler patches

[`compiler/upstream_patches/`](compiler/upstream_patches/) contains tested patches originally developed against `anomalyco/blood` (`dev` @ `856bb9c1`, 36/36 upstream compiler tests passing) adding native `riscv32imc`/`riscv32imac`/`riscv32imafc` targets, `TargetRuntime.EmbeddedFreestanding`, and compact RV32C alignment, alongside four design notes in [`docs/upstream-rfcs/`](docs/upstream-rfcs/). See [`compiler/upstream_patches/README.md`](compiler/upstream_patches/README.md) for the rebase note on `v0.0.24` (`bafc61c2`).

## License

MIT. See [LICENSE](LICENSE).
