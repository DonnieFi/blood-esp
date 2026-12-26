# blood-esp

Bare-metal ESP32-C6 (RISC-V RV32IMAC) toolchain, Peripheral Access Crate, HAL, and hardware benchmarks for [Blood](https://github.com/anomalyco/blood).

Firmware boots directly from the ESP32-C6 ROM without ESP-IDF or FreeRTOS and builds with stock Blood `0.0.23` (no compiler fork required). The build pipeline compiles Blood through its normal frontend, ownership checker, linear-type verifier, and BIR static prover, then retargets the 32-bit freestanding LLVM IR to `riscv32-unknown-none-elf` with full LTO, 32-bit induction-variable narrowing, and automatic Hot-IRAM (`-O3`) / Cold-Flash (`-Oz`) placement.

## Packages and tools

- [`pac/esp32c6`](pac/esp32c6): Generated ESP32-C6 register addresses, bitmasks, and shifts across 17 peripheral modules (12,769 `u32` constants, `caps: []`), plus [`pac/esp32c6_gen.py`](pac/esp32c6_gen.py) for Espressif headers and CMSIS-SVD files.
- [`hal/esp_hal`](hal/esp_hal): Pure-Blood bare-metal HAL with refinement-typed `Pin` (`<= 30`) and GDMA `Channel` (`<= 2`), `linear` `DmaTransfer` handles, GPIO, open-drain I2C, UART, SYSTIMER/cycle counter, SPI2, GDMA, and an in-memory `SimBus` layer for host tests.
- [`compiler/ir_pipeline`](compiler/ir_pipeline): Blood IR to RV32IMAC full-LTO retargeter (`retarget_rv32.py`), Compact-32 loop narrowing, and automatic Hot-IRAM / Cold-Flash tiering.
- [`compiler/rt`](compiler/rt): Bare-metal ESP32-C6 startup (`start.S`), linker script (`esp32c6.ld`), minimal freestanding runtime (`blood_rt_embedded.c`, 0 B `.data`/`.bss` when unused), and LTO-inlined MMIO/CSR intrinsics (`esp_intrinsics.c`).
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

Forgetting `tx` without calling `wait_complete(move tx)` or `cancel(move tx)` fails at compile time (`linear_not_consumed`).

## Requirements

- [Blood](https://github.com/anomalyco/blood) `0.0.23`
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

- [`examples/blinky`](examples/blinky): Minimal bare-metal firmware (`1,776 B` Flash `.text`, `1,036 B` IRAM `.text`, `0 B` static SRAM) running FNV-1a and a 2,000-write MMIO toggle burst.
- [`examples/linear_dma_sensor`](examples/linear_dma_sensor): Pure-Blood `esp_hal` GPIO, SYSTIMER, UART, and `linear` GDMA lifecycle demo with host `SimBus` tests.
- [`examples/iram_hot_cold`](examples/iram_hot_cold): A/B comparison of XIP Flash cache-miss latency vs. automatic Hot-IRAM placement using `Cache_Invalidate_ICache_Items`.
- [`examples/blood_liquid`](examples/blood_liquid): Interactive 100 FPS FLIP fluid simulation on a 128x64 I2C OLED (`SSD1306`/`SSD1315`) and `MMA8452Q` 3-axis accelerometer (`1,354` particles in `1x1` mode, `453` in `2x2` mode, `0` `unsafe`, `0` heap allocs, `0 B` static SRAM, `0` divisions and `0` traps across all 9 hot IRAM kernels).
  - Wiring: shared I2C on `GPIO6` (SDA) and `GPIO7` (SCL) at `3V3`/`GND` (swapped SDA/SCL on the accelerometer is auto-detected); buttons `K1`–`K4` on `GPIO4` (toggle `1x1`/`2x2`), `GPIO5` (re-form/melt), `GPIO1` (cycle orientation), and `GPIO0` (FPS HUD).

```sh
./tools/blood-esp run . blood_liquid.main \
    -o build/blood_liquid --name blood_liquid --tiering auto --opt O3 \
    --port /dev/serial/by-id/<YOUR-ESP32-C6-PORT> --timeout 10
```

## Benchmarks

Comparison of Blood (`0.0.23` + `blood-esp`), Safe `no_std` Rust (`rustc 1.99.0`, `#[forbid(unsafe_code)]`, fat LTO), and idiomatic C++20 (`clang++ 23.1.8`, `-flto -fno-exceptions -fno-rtti`) on an ESP32-C6 (QFN40, rev v0.2, 160 MHz HP core, DIO 80 MHz Flash). All 8 binaries share the same `compiler/rt/` startup, PLL setup, linker script, and `CSR_PCCR_MACHINE` cycle counter, measured as the median of 3 hardware resets with bit-for-bit verified checksums. Full methodology, `-Oz` numbers, disassembly notes, and raw logs are in [`results/esp32c6-hardware-report.md`](results/esp32c6-hardware-report.md).

| Workload (160 MHz cycles, lower is better) | Blood `auto` (`-O3` IRAM / `-Oz` Flash) | Blood `flash` (`-O3`) | Rust Safe (`-O3` fat-LTO) | C++20 (`-O3` LTO) | C++20 `IRAM_ATTR` (`-O3` LTO) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `crc32_slice` (10x4 KB) | **450,816** | 452,744 | 534,128 | 493,180 | 495,197 |
| `telemetry_parse` (20x64 frames) | 167,426 | 173,198 | 299,210 | **149,658** | 156,556 |
| `dsp_fir_q15` (10x512x16 taps) | **333,622** | 336,556 | 470,638 | 360,848 | 367,078 |
| `mmio_gpio_burst` (10k writes) | 360,131 | 360,451 | 360,446 | 360,130 | **360,118** |
| `sm_cold` (post I-cache inv) | **43,133** | 78,668 | 80,830 | 78,542 | 43,642 |
| `sm_warm` (10x128 pkts) | **417,939** | 421,508 | 434,884 | 423,001 | 423,197 |
| `fnv1a_4k` (20x4 KB) | **491,905** | 493,303 | 575,414 | 492,529 | 492,802 |
| Geomean vs. Blood `auto` | 1.000x | 1.099x | 1.316x | 1.100x | 1.021x |
| Total code / `.rodata` | 11,624 / **800 B** | 11,636 / **800 B** | 13,344 / 1,888 B | **11,216** / 1,712 B | 11,696 / 1,712 B |
| Loop bounds-check calls | **0** | **0** | 26 | 0 *(unchecked)* | 0 *(unchecked)* |

Blood's gains come from BIR static proof elision (0 bounds-check calls in safe loops vs. 26 in Safe Rust), guaranteed `noalias` on mutable slices (hoisting FIR coefficients without manual `__restrict__`), 32-bit induction narrowing with 4-byte loop fetch alignment, and automatic Hot-IRAM placement on cold-cache paths. Re-run the full suite on hardware with `python3 bench/run_benchmarks.py --port <PORT> --runs 3`.

## Upstream compiler patches

[`compiler/upstream_patches/`](compiler/upstream_patches/) contains tested patches against `anomalyco/blood` (`dev` @ `856bb9c1`, 36/36 upstream compiler tests passing) adding native `riscv32imc`/`riscv32imac`/`riscv32imafc` targets, `TargetRuntime.EmbeddedFreestanding`, and compact RV32C alignment, alongside four design notes in [`docs/upstream-rfcs/`](docs/upstream-rfcs/).

## License

MIT. See [LICENSE](LICENSE).
