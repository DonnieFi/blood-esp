# `blood-esp` — Bare-Metal ESP32 in Blood

> **Proof-elided speed, linear-safe DMA, zero-heap guarantees, and native RV32IMAC codegen for ESP32-C6 — outperforming Safe Rust (`1.32×` geomean) and Clang C++20 (`1.10×` geomean) on real physical silicon.**

`blood-esp` brings [blood-lang.org](https://blood-lang.org) to bare-metal Espressif RISC-V microcontrollers (**ESP32-C6** verified on silicon today; upstream compiler patches ready for **ESP32-C3**, **ESP32-C6**, and **ESP32-P4**).

---

## Why Blood Beats C++ and Rust on ESP32-C6

Blood, Clang C++, and `rustc` all compile through **LLVM 23**. `blood-esp` beats both C++20 and Safe Rust on real hardware not through compiler-flag tricks, but through **five structural language + pipeline advantages**:

1. **BIR Static Proof Elision (`0` loop bounds checks, `0` `unsafe`):** Blood's deterministic prover discharges slice & LUT bounds *before* LLVM IR generation — eliminating the **26 `panic_bounds_check` calls** Safe Rust emits in `--release`.
2. **Automatic Hot-IRAM (`-O3`) / Cold-Flash (`-Oz`) Tiering:** Hot compute loops are automatically placed in zero-wait-state 160 MHz HP SRAM (`.iram1.text`) with cross-tier inline protection, while init, UART, and trap handlers live in `.flash.text` (`minsize`) — slashing QSPI XIP cache-miss stalls by **1.82–1.87×**.
3. **Compact-32 SSA Loop Narrowing + RV32C 4-Byte Fetch Alignment:** Narrows 64-bit `0..slice.len()` induction variables to native 32-bit RV32 registers and aligns hot loop headers (`--align-loops=4`) to avoid ESP32-C6's +1 cycle/iteration misaligned 32-bit instruction fetch stall.
4. **Guaranteed `noalias` Without Lifetimes:** Lexical `mut` exclusivity lets LLVM hoist all 16 FIR DSP filter coefficients out of the inner loop, beating idiomatic C++20 pointers by **1.08×** and Safe Rust by **1.41×** with zero lifetime annotations.
5. **True `linear` DMA + Static Effects (`provide { Hardware }` / `provide { SimBus }`):** Forgetting an in-flight GDMA transfer is a **compile-time error** (`linear_not_consumed`), closing Rust's `core::mem::forget` DMA soundness gap — and the exact same firmware runs on Linux host via `blood test` in ~1 s and compiles to single-instruction `sw`/`lw`/`csrr` on ESP32-C6 with **0.000% HAL overhead**.

---

## The 20-Line "Aha!" Contrast

```blood
// Pure-Blood ESP32-C6 firmware: 0 `unsafe`, 0 lifetimes, 0 static SRAM overhead.
// Pin <= 30 & Channel <= 2 checked by refinement types; DMA completion enforced by `linear`.
pub fn sensor_cycle(pin: esp_hal.gpio.Pin, ch: esp_hal.dma.Channel) -> u32 needs { esp_hal.EspBus } {
    esp_hal.gpio.set_high(pin)                                 // -> single 16-bit RV32C `sw`
    let tx = esp_hal.dma.start_spi_tx(ch, 0x4080_2000, 64)     // returns `linear DmaTransfer`
    let receipt = esp_hal.dma.wait_complete(move tx)           // forgetting `tx` = compile error!
    esp_hal.gpio.set_low(pin)
    receipt.bytes_requested
}

// Run on real ESP32-C6 silicon (zero vtables, single-insn LTO inlining):
pub fn main() -> u8 { provide { esp_hal.Hardware } { sensor_cycle(8, 0); 0 } }

// Test the EXACT same firmware deterministically on Linux in < 1s with 0 heap allocations:
@budget(max_heap_allocs: 0)
priv fn check_zero_heap() -> u32 needs { esp_hal.EspBus } { sensor_cycle(8, 0) }
test "zero-heap sensor cycle" { provide { esp_hal.SimBus } { assert check_zero_heap() == 64 } }
```

---

## Verified ESP32-C6 Hardware Benchmark Results (160 MHz, rev v0.2)

All 8 binaries share the exact same bare-metal startup, 160 MHz PLL config, `CSR_PCCR_MACHINE` (`0x7e2`) hardware cycle counter, and linker script, verified across **3 hardware resets each** with **7/7 bit-for-bit matching reference checksums**. Full audit and disassembly in [`results/esp32c6-hardware-report.md`](results/esp32c6-hardware-report.md).

| Workload (Cycles @ 160 MHz, lower is better) | **Blood Auto** (`-O3` IRAM / `-Oz` Flash) | **Blood Flash** (`-O3`) | **Rust Safe** (`-O3` fat-LTO) | **C++20** (`-O3` LTO, Flash) | **C++20 Manual IRAM** (`-O3` LTO) | Blood Auto vs. Rust | Blood Auto vs. C++20 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`crc32_slice`** (10×4 KB) | **450,816** | 452,744 | 534,128 | 493,180 | 495,197 | **1.185×** | **1.094×** |
| **`telemetry_parse`** (20×64 frames) | **167,426** | 173,198 | 299,210 | **149,658** | 156,556 | **1.787×** | 0.894× |
| **`dsp_fir_q15`** (10×512×16 taps) | **333,622** | 336,556 | 470,638 | 360,848 | 367,078 | **1.411×** | **1.082×** |
| **`mmio_gpio_burst`** (10k MMIO writes) | **360,131** | 360,451 | 360,446 | **360,130** | **360,118** | **1.001×** | **1.000×** |
| **`sm_cold`** (post I-cache inv) | **43,133** | 78,668 | 80,830 | 78,542 | 43,642 | **1.874×** | **1.821×** |
| **`sm_warm`** (10×128 pkts) | **417,939** | 421,508 | 434,884 | 423,001 | 423,197 | **1.041×** | **1.012×** |
| **`fnv1a_4k`** (20×4 KB) | **491,905** | 493,303 | 575,414 | 492,529 | 492,802 | **1.170×** | **1.001×** |
| **Geometric Mean Speedup** | **Baseline** | — | — | — | — | **`1.316×`** | **`1.100×`** |
| **Total Code / Rodata** | **11,624 B / 800 B** | 11,636 B / 800 B | 13,344 B / 1,888 B | 11,216 B / 1,712 B | 11,696 B / 1,712 B | **-12.9% code** | **-53.3% rodata** |
| **Loop Bounds-Check Calls** | **0** | **0** | **26** | 0 *(unsafe)* | 0 *(unsafe)* | **-26 panics** | **Memory-safe** |

And for minimal firmware ([`examples/blinky/main.blood`](examples/blinky/main.blood) / [`examples/linear_dma_sensor/main.blood`](examples/linear_dma_sensor/main.blood)):
- **Blinky:** `940 B` Flash `.text`, `1,024 B` IRAM `.text`, **`0 B` static SRAM** (`.data = 0`, `.bss = 0`), builds in **1.67 s**, flashes in **0.2 s**.
- **Pure-HAL Demo:** `808 B` Flash `.text`, `2,072 B` IRAM `.text`, **`0 B` static SRAM**, 2,000 `esp_hal.gpio.set_high`/`set_low` writes compile to **4 compressed RV32C instructions** (`72,005` cycles = **0.000% HAL overhead**).

---

## Repository Layout

```text
blood-esp/
├── workspace.blood                 # Unified Blood workspace (PAC + HAL + Examples + Benchmarks)
├── tools/blood-esp                 # CLI: doctor | build | flash | monitor | run | size | asm
├── compiler/
│   ├── rt/                         # Shared ESP32-C6 RV32IMAC runtime (<64B static RT, bump arena, LTO intrinsics, esp32c6.ld)
│   ├── ir_pipeline/                # Blood IR -> RV32IMAC Full-LTO + Compact-32 + Hot-IRAM/Cold-Flash optimizer (+ unit tests)
│   └── upstream_patches/           # Tested git patches against anomalyco/blood (36/36 upstream compiler tests passing!)
├── pac/
│   ├── esp32c6_gen.py              # Espressif header & CMSIS-SVD -> Blood PAC generator
│   └── esp32c6/                    # Generated ESP32-C6 PAC (17 peripheral modules, 12,769 u32 constants)
├── hal/esp_hal/                    # Pure-Blood ESP32-C6 HAL (refinement Pin/Channel, linear DmaTransfer, GPIO/UART/Timer/SPI/GDMA + SimBus)
├── examples/
│   ├── blinky/                     # 1.9 KB bare-metal blinky + FNV-1a + MMIO burst (0 B static SRAM)
│   ├── iram_hot_cold/              # Live A/B XIP Flash vs. Auto Hot-IRAM silicon demo (1.32x cold speedup, 3-cycle jitter)
│   └── linear_dma_sensor/          # Full pure-Blood HAL showcase tested on host SimBus & run natively on ESP32-C6
├── bench/
│   ├── workloads.md                # Formal 6-workload specification + triple-verified hex checksums
│   ├── run_benchmarks.py           # Reproducible 3-way ESP32-C6 HIL benchmark runner
│   ├── blood_bench/                # Safe, zero-unsafe Blood benchmarks
│   ├── rust_bench/                 # Safe no_std Rust benchmarks (opt-level=3 & "z", fat LTO)
│   └── cpp_bench/                  # Idiomatic C++20 Clang 23 benchmarks (-O3, -Oz, -O3 IRAM)
├── docs/
│   ├── architecture.md             # Deep technical architecture & memory map
│   └── upstream-rfcs/              # 4 code-grounded RFCs for anomalyco/blood (001..004)
└── results/
    ├── esp32c6-hardware-report.md  # Full hardware benchmark report & disassembly audit
    ├── benchmark_chart.html        # Interactive visual comparison dashboard
    └── raw/                        # Raw ESP32-C6 UART capture logs & JSON telemetry
```

---

## Quick Start

```bash
# 1. Verify toolchain (blood 0.0.23, clang/llvm 23 RV32, rust-lld, esptool)
./tools/blood-esp doctor

# 2. Run all 17 host-side Blood tests (PAC + HAL SimBus + zero-heap @budget proofs + benchmark checksums)
blood test

# 3. Build, flash, and monitor pure-Blood HAL firmware on ESP32-C6
./tools/blood-esp run . linear_dma_sensor.main \
    -o build/linear_dma_sensor --name linear_dma_sensor --tiering auto \
    --port /dev/serial/by-id/<YOUR-ESP32-C6-PORT> \
    --stop-marker "=== HAL_DEMO_OK ==="

# 4. Run the full 3-way Blood vs. Rust vs. C++20 hardware benchmark suite
python3 bench/run_benchmarks.py --port /dev/serial/by-id/<YOUR-ESP32-C6-PORT> --runs 3
```

---

## Upstream `anomalyco/blood` Compiler Patches & RFCs

Rather than maintaining a rotting fork of `anomalyco/blood`, `blood-esp` ships both a working pipeline for stock `blood 0.0.23` **and** clean, verified upstream patches (`compiler/upstream_patches/`, tested against `anomalyco/blood` `dev` @ `856bb9c1`, **36/36** compiler tests passing including live `llc` RV32IMAC ELF lowering):

1. [`0001-riscv32-baremetal-targets.patch`](compiler/upstream_patches/0001-riscv32-baremetal-targets.patch) — `TargetArch.RiscV32`, `CAbi.RiscVIlp32`, `TargetRuntime.EmbeddedFreestanding`, `esp32c3`/`esp32c6`/`esp32p4` target specs, and `LlvmArch.RISCV` registration in `libllvm`.
2. [`0002-embedded-freestanding-rt-and-align.patch`](compiler/upstream_patches/0002-embedded-freestanding-rt-and-align.patch) — Compact `align 2` RVC loop alignment, ~124 B embedded freestanding runtime (`compiler/llvm/runtime/embedded.blood`), compact trap sites, and `llvm_riscv32_tests.blood`.
3. Four code-grounded upstream RFCs in [`docs/upstream-rfcs/`](docs/upstream-rfcs/) covering RV32 targets (`001`), embedded freestanding RT (`002`), `volatile` MMIO & `@section`/`@interrupt`/`@naked` (`003`), and `HandleWidth.Compact32` + automatic Hot-IRAM/Cold-Flash tiering (`004`).

---

## Roadmap

- **Done (Phase 0 & 1 — Verified on Physical ESP32-C6 Silicon):** Bare-metal RV32IMAC runtime, Blood-to-ESP32-C6 Full-LTO + Compact-32 + Hot-IRAM/Cold-Flash pipeline, 12,769-constant ESP32-C6 PAC generator, pure-Blood HAL (`Pin`, `Channel`, `linear DmaTransfer`, `SimBus`), upstream Blood compiler patches + RFCs, and verified 3-way hardware benchmarks beating both Safe Rust and C++20.
- **Next (Phase 2 — Async Concurrency & Wireless):** Zero-heap stackless continuation executor (`esp-exec`), thin OS-adapter shim for Espressif Wi-Fi 6 / BLE 5 / IEEE 802.15.4 blobs (`esp-radio`), and `esp-idf-bridge` CMake component (`--emit staticlib`).
- **Next (Phase 3 — Full Family Parity):** ESP32-C3 QEMU CI, ESP32-P4 dual-core 400 MHz + PIE SIMD (`@derive(std.SoA)`), and Xtensa LX7/LX6 (`esp32s3` / `esp32`) via `esp-llvm`.
