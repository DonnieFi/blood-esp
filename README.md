# blood-esp

Bare-metal ESP32-C6 (RISC-V RV32IMAC) toolchain, Peripheral Access Crate, HAL, and hardware benchmarks for [Blood](https://github.com/anomalyco/blood).

<p align="center">
  <img src="docs/blood_liquid.webp" alt="1,354-particle FLIP fluid simulation running at 100 FPS in bare-metal Blood on an ESP32-C6 with I2C OLED and accelerometer" width="520" />
</p>

Firmware runs bare-metal without ESP-IDF or FreeRTOS (loaded by the board's existing ESP32-C6 second-stage bootloader at `0x0`) and builds with stock Blood `0.0.25` (no compiler fork required). The build pipeline compiles Blood through its normal frontend, ownership checker, linear-type verifier, and BIR static prover, then retargets the 32-bit freestanding LLVM IR to `riscv32-unknown-none-elf` with full LTO, ABI/intrinsic verification, and automatic Hot-IRAM (`-O3`) / Cold-Flash (`-Oz`) placement.

## Packages and tools

- [`pac/esp32c6`](pac/esp32c6): Generated ESP32-C6 register addresses, bitmasks, and shifts across 17 peripheral modules (12,769 `u32` constants, `caps: []`), plus [`pac/esp32c6_gen.py`](pac/esp32c6_gen.py) for Espressif headers and CMSIS-SVD files.
- [`hal/esp_hal`](hal/esp_hal): Pure-Blood bare-metal HAL with refinement-typed `Pin` (`<= 30`) and GDMA `Channel` (`<= 2`), `linear` `DmaTransfer` lifecycle handles, GPIO, open-drain I2C, UART, SYSTIMER/cycle counter, SPI2, GDMA, and an in-memory `SimBus` layer for host tests.
- [`net/blood_net`](net/blood_net): Pure-Blood, `0` `unsafe`, `0`-heap TCP/IP + UDP + DHCP stack (Ethernet, ARP, IPv4, ICMP echo, DHCP server & client, 4-slot TCP, UDP, RFC 1071 checksums, 21 host tests).
- [`compiler/ir_pipeline`](compiler/ir_pipeline): Blood IR to RV32IMAC full-LTO retargeter (`retarget_rv32.py`) with automatic Hot-IRAM / Cold-Flash tiering, call-graph hot propagation, C-ABI/Wasm-intrinsic validation, and `--wifi` bare-metal wireless builds.
- [`compiler/rt`](compiler/rt): Bare-metal ESP32-C6 startup (`start.S`), linker script (`esp32c6.ld`, reserving separate 8 KB `.dram0.heap` and 8 KB `.dram0.arena` pools), minimal freestanding runtime (`blood_rt_embedded.c`, 0 B `.data`/`.bss` when unused), and LTO-inlined MMIO/CSR intrinsics (`esp_intrinsics.c`).
- [`compiler/wifi_rt`](compiler/wifi_rt): Bare-metal ESP32-C6 Wi-Fi & crash-safe double-buffered QSPI Flash persistence runtime (`start_wifi.S`, preemptive CLINT MSIP scheduler + PLIC IRQs + 16B-aligned heap in `wifi_osi.c`, PHY init in `wifi_phy_c6.c`, A/B CRC-32 Flash store in `flash_store.c`, ROM scripts, and SHA-256-verified `fetch_blobs.py` for Espressif RF blobs — NO ESP-IDF, NO FreeRTOS, NO lwIP).
- [`tools/blood-esp`](tools/blood-esp): CLI wrapper for `doctor`, `build` (with `--wifi`, `--wifi-stack-kb`, `--ap-ssid`, `--sta-ssid`/`--sta-pass-file`), `flash`, `monitor`, `run`, `size`, and `asm`.
- [`examples/`](examples/): Runnable ESP32-C6 firmware (`blinky`, `linear_dma_sensor`, `iram_hot_cold`, `blood_liquid`, and `wifi_echo`).
- [`bench/`](bench/): Reproducible hardware-in-the-loop benchmark suite comparing Blood, `no_std` Safe Rust, and C++20 on physical ESP32-C6 silicon.

## Example

A pure-Blood GPIO + GDMA cycle using `esp_hal`. `esp_hal.Hardware` inlines down to single RV32C `sw`/`lw`/`csrr` instructions on chip, while `esp_hal.SimBus` runs the same function on Linux under `blood test`:

```blood
pub fn sensor_cycle(pin: esp_hal.gpio.Pin, ch: esp_hal.dma.Channel, desc_addr: u32) -> u32 needs { esp_hal.EspBus } {
    esp_hal.gpio.set_high(pin)
    let tx = esp_hal.dma.start_spi_tx(ch, desc_addr, 64)
    let receipt = esp_hal.dma.wait_complete(move tx)
    esp_hal.gpio.set_low(pin)
    if receipt.completed { receipt.bytes_requested } else { 0 }
}

pub fn main() -> u8 {
    provide { esp_hal.Hardware } {
        let _ = sensor_cycle(8, 0, 0x4080_2000)
        0
    }
}

@budget(max_heap_allocs: 0)
priv fn check_zero_heap() -> u32 needs { esp_hal.EspBus } {
    sensor_cycle(8, 0, 0x4080_2000)
}

test "zero-heap sensor cycle" {
    provide { esp_hal.SimBus } {
        assert check_zero_heap() == 64
    }
}
```

Forgetting `tx` without calling `wait_complete(move tx)` or `cancel(move tx)` fails at compile time (`linear_not_consumed`). `DmaTransfer` enforces handle lifecycle consumption rather than exclusive buffer/channel borrowing.

## Requirements

- [Blood](https://github.com/anomalyco/blood) `0.0.25`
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

- [`examples/blinky`](examples/blinky): Minimal bare-metal firmware (`900 B` Flash `.text`, `1,432 B` IRAM `.text`, `0 B` static `.data`/`.bss`) running FNV-1a and a 2,000-write MMIO toggle burst.
- [`examples/linear_dma_sensor`](examples/linear_dma_sensor): Pure-Blood `esp_hal` GPIO, SYSTIMER, UART, and `linear` GDMA lifecycle demo with host `SimBus` tests.
- [`examples/iram_hot_cold`](examples/iram_hot_cold): A/B comparison of XIP Flash cache-miss latency vs. automatic Hot-IRAM placement using `Cache_Invalidate_ICache_Items`.
- [`examples/blood_liquid`](examples/blood_liquid): Interactive FLIP fluid simulation running at a 100 Hz physics target (~99–100 FPS) on a 128x64 I2C OLED (`SSD1306`/`SSD1315`) and `MMA8452Q` 3-axis accelerometer (`1,354` particles in `1x1` mode, `453` in `2x2` mode, `0` `unsafe`, `0` heap allocs, `0 B` static `.data`/`.bss`, `0` divisions and `0` traps across all 6 FLIP physics IRAM kernels).
  - Wiring: shared I2C on `GPIO6` (SDA) and `GPIO7` (SCL) at `3V3`/`GND` (swapped SDA/SCL on the accelerometer is auto-detected); buttons `K1`–`K4` on `GPIO4` (toggle `1x1`/`2x2`), `GPIO5` (re-form/melt), `GPIO1` (cycle orientation), and `GPIO0` (FPS HUD).

```sh
./tools/blood-esp run . blood_liquid.main \
    -o build/blood_liquid --name blood_liquid --tiering auto --opt O3 \
    --port /dev/serial/by-id/<YOUR-ESP32-C6-PORT> --timeout 10
```

- [`examples/wifi_echo`](examples/wifi_echo): Bare-metal Wi-Fi SoftAP/STA TCP echo server (port `7`) + ARP/ICMP ping + DHCP + crash-safe QSPI Flash boot counter built on `compiler/wifi_rt` + `net/blood_net` (`0` `unsafe`, `0` Blood heap allocations, NO ESP-IDF/FreeRTOS/lwIP). Fetch the pinned Espressif RF blobs once (verified by SHA-256), then build with `--wifi`:

```sh
python3 compiler/wifi_rt/fetch_blobs.py
./tools/blood-esp run . wifi_echo.main --wifi \
    -o build/wifi_echo --name wifi_echo --ap-ssid BLOOD-ESP \
    --port /dev/serial/by-id/<YOUR-ESP32-C6-PORT> --timeout 10
```

## Benchmarks

<p align="center">
  <img src="results/benchmark_chart.png" alt="ESP32-C6 Hardware Benchmarks: Bare-Metal Blood vs Safe Rust and C++20" width="840" />
</p>

Comparison of Blood (`0.0.25` + `blood-esp`, `opt -passes=default<O3>` with `optsize minsize` on cold/Oz functions), Safe `no_std` Rust (`rustc 1.99.0`, `#[forbid(unsafe_code)]` on all compute bodies, `-C linker-plugin-lto`, both baseline and bounds-elided `opt-safe` + manual `.iram1.text`), and C++20 (`clang++ 23.1.8`, `-fno-exceptions -fno-rtti`, `llvm-link` + `clang -O3` bitcode LTO, both idiomatic and `__restrict__` + manual `.iram1.text`) on an ESP32-C6 (QFN40, rev v0.2, 160 MHz HP core, DIO 80 MHz Flash). All 3 languages execute identical algorithms from [`bench/workloads.md`](bench/workloads.md), and all 3 tuned tiers (`blood_auto`, `rust_opt_*`, `cpp_o3_restrict_iram`) use symmetric RV32IMAC tuning (`sifive-e31` scheduling, 4-byte loop alignment, post-RA scheduling). All 11 binaries share the same `compiler/rt/` startup, PLL setup, linker script, and `CSR_PCCR_MACHINE` cycle counter, measured as the median of 3 hardware resets with bit-for-bit verified checksums. Full 11-variant tables, `-Oz` numbers, ELF hashes, and raw logs are in [`results/esp32c6-hardware-report.md`](results/esp32c6-hardware-report.md).

| Workload (160 MHz cycles, lower is better) | Blood `auto` (`-O3` IRAM / `-Oz` Flash) | Blood `flash` (`-O3`) | Rust Safe (`-O3`) | Rust Safe Opt (`-O3` IRAM) | C++20 (`-O3`) | C++20 Tuned (`__restrict__` IRAM) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `dsp_fir_q15` (10x512x16 taps) | 272,174 | 276,047 | 784,355 | 273,851 | 355,776 | **269,977** |
| `telemetry_parse` (20x64 frames) | **130,079** | 134,643 | 149,708 | 135,438 | 131,646 | 137,426 |
| `fnv1a_4k` (20x4 KB) | **409,980** | 411,104 | 575,174 | 411,290 | 574,335 | 411,001 |
| `crc32_slice` (10x4 KB) | 450,850 | 453,016 | 493,380 | 415,932 | 452,288 | **415,931** |
| `sm_warm` (10x128 pkts) | **412,007** | 412,020 | 425,920 | 412,592 | 419,023 | 417,787 |
| `sm_cold` (post I-cache inv, Flash vs. IRAM) | 42,813 | 77,159 | 79,684 | **42,760** | 78,128 | 42,957 |
| **Compute + Cold geomean (6)** (Blood `auto` speedup) | 1.000x | 1.114x | 1.463x | 0.995x | 1.229x | 0.998x |
| `mmio_gpio_burst` (10k writes, APB bus floor) | 360,129 | 360,200 | 360,544 | 360,051 | 360,114 | **360,018** |
| Total code / `.rodata` | 12,628 / **752 B** | 12,360 / **752 B** | 11,928 / 1,792 B | 11,380 / 1,808 B | **11,332** / 1,648 B | 11,844 / 1,648 B |
| Kernel bounds-check calls | **0** | **0** | 3 | **0** | 0 *(unchecked)* | 0 *(unchecked)* |

Across the 6 compute + cold-cache workloads, Blood `auto` runs **1.46x faster than baseline Safe Rust** (`1.39x` warm compute, `1.86x` cold wake), **1.23x faster than idiomatic C++20** (`1.14x` warm compute, `1.31x` FIR via automatic `noalias`, `1.82x` cold wake via automatic Hot-IRAM), and matches hand-tuned IRAM tiers within 0.2%-0.5% (`0.998x` vs. C++20 `__restrict__` IRAM, `0.995x` vs. bounds-elided Safe Rust IRAM) while winning `telemetry_parse`, `fnv1a_4k`, and `sm_warm` outright with `0` `unsafe` and 2.2x-2.4x smaller `.flash.rodata` (`752 B`). Because stock Blood's `wasm32` target still carries 64-bit slice lengths, Blood kernels bound lengths with `requires len <= 0xFFFF_FFFF` and iterate with `u32` counters (0 inner kernel bounds checks, 3 one-time entry `requires` checks across the 10 kernels) to avoid RV32 64-bit loop overhead cleanly. Re-run the full suite on hardware with:

```sh
bash bench/blood_bench/build.sh && bash bench/rust_bench/build.sh && bash bench/cpp_bench/build.sh
python3 bench/run_benchmarks.py --port <PORT> --runs 3
python3 bench/generate_report.py
```

## Upstream compiler patches

[`compiler/upstream_patches/`](compiler/upstream_patches/) contains tested patches against `anomalyco/blood` (`dev` @ `1e05ab62`, 36/36 upstream compiler tests passing) adding native `riscv32imc`/`riscv32imac`/`riscv32imafc` targets, `TargetRuntime.EmbeddedFreestanding`, and compact RV32C alignment, alongside four design notes in [`docs/upstream-rfcs/`](docs/upstream-rfcs/).

## License

MIT. See [LICENSE](LICENSE).
