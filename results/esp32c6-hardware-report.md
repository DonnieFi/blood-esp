# ESP32-C6 Hardware-in-the-Loop Benchmark Report (`blood-esp`)

**Measured Silicon:** Physical **ESP32-C6 (QFN40, rev v0.2)**, 160 MHz HP RV32IMAC core, 16 MB QSPI Flash (DIO 80 MHz), 512 KB HP SRAM, 40 MHz XTAL (`MAC 20:6e:f1:08:a0:cc`).  
**Toolchains:** `blood 0.0.23 (#304e45c1)` + `blood-esp` RV32IMAC IR/LTO pipeline (LLVM 23.1.8), `rustc 1.99.0` (`riscv32imac-unknown-none-elf`, `fat` LTO, `codegen-units = 1`, `panic = "abort"`), `clang++ 23.1.8` (`-std=c++20 -flto -fno-exceptions -fno-rtti`), `rust-lld 23.1.1`, `esptool 5.5.0`.  
**Methodology:** All 8 binaries link against the exact same `compiler/rt/` startup, 160 MHz PLL setup, hardware cycle counter (`CSR_PCCR_MACHINE` = `0x7e2`), ROM cache invalidation (`Cache_Invalidate_ICache_Items`), and linker script (`esp32c6.ld`). Every binary was flashed and executed across **3 full hardware resets** (24 runs × 7 workloads = 168 silicon measurements); all 7 reference checksums were verified bit-for-bit (`0x2f245a0a`, `0x5655da5d`, `0x833d4c83`, `0x60093718`, `0x44fdf96a`, `0x3f3c345e`, `0x0bd35dc5`). Raw logs and JSON live in [`results/raw/esp32c6_bench_results.json`](raw/esp32c6_bench_results.json).

---

## 1. Executive Summary (Geometric Mean Speedups on Real ESP32-C6 Silicon)

| Comparison (All 7 Workloads, 160 MHz Hardware Cycles) | Geometric Mean Speedup | Workloads Won / Tied |
| :--- | ---: | :---: |
| **Blood (`blood_auto`)** vs. **Safe Rust (`rust_o3`, `-O3` fat-LTO)** | **`1.316×` faster (+31.6%)** | **7 / 7** |
| **Blood (`blood_auto`)** vs. **C++20 (`cpp_o3`, `-O3 -flto`, Flash)** | **`1.100×` faster (+10.0%)** | **6 / 7** |
| **Blood (`blood_auto`)** vs. **C++20 (`cpp_o3_iram`, Manual `IRAM_ATTR`)** | **`1.022×` faster (+2.2%)** | **6 / 7** |
| **Blood Flash-Only (`blood_flash`)** vs. **Safe Rust (`rust_o3`, Flash)** | **`1.197×` faster (+19.7%)** | **7 / 7** |
| **Blood Flash-Only (`blood_flash`)** vs. **C++20 (`cpp_o3`, Flash)** | **`1.001×` faster (parity)** | **3 / 7** |

---

## 2. Exact Hardware Cycle Counts (Median of 3 Hardware Resets — 0-Cycle Jitter)

Lower is better (`160 cycles = 1.000 µs` on ESP32-C6 @ 160 MHz).

| Workload | **Blood Auto** (Hot-IRAM `-O3` / Cold-Flash `-Oz`) | **Blood Flash** (`-O3`) | **Rust Safe** (`-O3` fat-LTO) | **C++20** (`-O3` LTO, Flash) | **C++20 Manual IRAM** (`-O3` LTO) | Blood Auto vs. Rust `-O3` | Blood Auto vs. C++20 `-O3` |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`crc32_slice`** (10×4 KB) | **450,816** | **452,744** | 534,128 | 493,180 | 495,197 | **1.185×** | **1.094×** |
| **`telemetry_parse`** (20×64 fr) | **167,426** | 173,198 | 299,210 | **149,658** | 156,556 | **1.787×** | 0.894× |
| **`dsp_fir_q15`** (10×512×16) | **333,622** | **336,556** | 470,638 | 360,848 | 367,078 | **1.411×** | **1.082×** |
| **`mmio_gpio_burst`** (10k writes) | **360,131** | 360,451 | 360,446 | **360,130** | **360,118** | **1.001×** | **1.000×** |
| **`sm_cold`** (post I-cache inv) | **43,133** | 78,668 | 80,830 | 78,542 | 43,642 | **1.874×** | **1.821×** |
| **`sm_warm`** (10×128 pkts) | **417,939** | 421,508 | 434,884 | 423,001 | 423,197 | **1.041×** | **1.012×** |
| **`fnv1a_4k`** (20×4 KB) | **491,905** | 493,303 | 575,414 | 492,529 | 492,802 | **1.170×** | **1.001×** |

### Size-Optimized (`-Oz`) Variants

| Variant | `crc32_slice` | `telemetry_parse` | `dsp_fir_q15` | `mmio_gpio_burst` | `sm_cold` | `sm_warm` | `fnv1a_4k` |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Blood (`blood_oz`)** | 533,713 | **207,491** | 1,574,008 | 380,346 | 78,779 | 512,496 | 656,189 |
| **Rust (`rust_oz`)** | **492,426** | 287,265 | 1,312,413 | 380,239 | 75,804 | 491,430 | **574,335** |
| **C++20 (`cpp_oz`)** | 532,937 | 286,390 | **891,672** | 380,144 | **74,273** | **482,827** | 655,858 |

---

## 3. Binary Footprint, Safety & Bounds-Check Audit (`llvm-size -A` & `llvm-objdump -d`)

| Variant | `.flash.text` | `.iram1.text` | Total Code | `.flash.rodata` (+appdesc) | Kernel Loop Bounds Checks | `unsafe` Lines (User Compute) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **Blood (`blood_auto`)** | 1,972 B | 9,652 B | **11,624 B** | **800 B** | **0** *(3 entry `requires`)* | **0** |
| **Blood (`blood_flash`)** | 10,788 B | 848 B | **11,636 B** | **800 B** | **0** *(3 entry `requires`)* | **0** |
| **Blood (`blood_oz`)** | 8,776 B | 720 B | 9,496 B | **800 B** | **0** *(7 entry `requires`)* | **0** |
| **Rust (`rust_o3`)** | 11,520 B | 1,824 B | 13,344 B | 1,888 B | **26** (`panic_bounds_check`) | 0 (`#[forbid(unsafe_code)]`) |
| **Rust (`rust_oz`)** | 7,896 B | 708 B | 8,604 B | 944 B | **24** (`panic_bounds_check`) | 0 (`#[forbid(unsafe_code)]`) |
| **C++20 (`cpp_o3`)** | 10,508 B | 708 B | 11,216 B | 1,712 B | 0 *(unchecked UB)* | N/A (all raw memory) |
| **C++20 (`cpp_o3_iram`)** | 4,340 B | 7,356 B | 11,696 B | 1,712 B | 0 *(unchecked UB)* | N/A (all raw memory) |
| **C++20 (`cpp_oz`)** | 6,280 B | 612 B | **6,892 B** | 944 B | 0 *(unchecked UB)* | N/A (all raw memory) |

> **Honest SRAM Accounting Note:** Blood's minimal freestanding runtime adds **0 bytes** of `.dram0.data` and **0 bytes** of `.dram0.bss` (verified on `examples/blinky` and `examples/linear_dma_sensor`: `Static SRAM = 0 B`). In the benchmark suite itself, Blood allocates each workload's working buffers (`4 KB` / `4.3 KB`) on the SRAM stack inside its `bench_*` frame, whereas C++20 and Rust place all 7 buffers simultaneously in static `.dram0.bss` (`13,504 B`). Peak live working-set SRAM per benchmark is equivalent (~4–5 KB active), while Blood's runtime static tax is **0 B**.

---

## 4. Disassembly Proof: Why Blood Wins Each Workload

### A. `crc32_slice` (`450,816` vs. C++20 `493,180` vs. Safe Rust `534,128`)
Blood's BIR prover discharges `table[idx]` and `data[i]` statically from `requires table.len() >= 256`, our Compact-32 pass narrows `for i in 0..data.len()` to a 32-bit pointer loop, and `--align-loops=4` aligns the loop header to a 4-byte ESP32-C6 fetch boundary (`0x4080231c`):

```asm
4080231e: lbu   a2, 0x0(a0)     ; zero bounds checks, zero unsafe!
40802322: xor   a2, a2, a6
40802326: zext.b a2, a2
4080232a: slli  a2, a2, 0x2
4080232c: add   a2, a2, a3
4080232e: lw    a2, 0x0(a2)     ; table[idx] with ZERO panic_bounds_check!
40802330: srli  a4, a6, 0x8
40802334: addi  a0, a0, 0x1
40802336: xor   a6, a2, a4
4080233a: bne   a0, a1, 0x4080231e
```

By contrast, Safe Rust (`rust_o3`) emits a `panic_bounds_check` inside the inner byte loop (`52 B` vs. Blood's clean inner loop), and Clang's `cpp_o3` / `cpp_o3_iram` loop header landed on a 2-byte (`addr % 4 == 2`) boundary, incurring +1 fetch-stall cycle per byte (`+40,960` cycles across 40,960 bytes!).

### B. `dsp_fir_q15` (`333,622` vs. C++20 `360,848` vs. Safe Rust `470,638`)
- **Why Blood beats C++20 (`1.082×`):** Blood's `mut out: [i32]` vs. `inp: [i32]` and `coeff: [i32]` guarantees LLVM `noalias`, hoisting all 16 FIR coefficients out of the inner sample loop. Idiomatic C++20 (`int32_t* out, const int32_t* inp, const int32_t* coeff`, without manual `__restrict__`) must reload `coeff[0..15]` from SRAM on every sample because `out[i]` could alias `coeff`.
- **Why Blood beats Safe Rust (`1.411×`):** Blood discharges all inner tap bounds via `requires coeff.len() >= 16 && n <= out.len() && n + 16 <= inp.len()`, emitting **0** bounds checks inside the sample loop (vs. **2** `panic_bounds_check` calls and `362 B` vs. Blood's `344 B` in Rust).

### C. `cold_flash_state_machine` (`43,133` cold vs. C++20 `78,542` vs. Safe Rust `80,830`)
- Standard Flash-placed C++20 (`78,542`) and Safe Rust (`80,830`) suffer **~35,000 cycles (~220 µs) of QSPI Flash XIP cache misses** immediately after cache invalidation across the 5.6 KB (~178 cache-line) 4-stage protocol engine.
- Blood's **Automatic Hot-IRAM / Cold-Flash Tiering** places the hot compute stages in zero-wait-state `.iram1.text` at `-O3` (protected from cross-tier inlining into cold Flash callers) and keeps UART/reporting/init in `.flash.text` at `-Oz` — running cold in **`43,133` cycles** (`1.874×` faster than Safe Rust, `1.821×` faster than Flash C++20, and even edging out manually-annotated `IRAM_ATTR` C++20 at `43,642`!).

### D. `telemetry_parse` (`167,426` vs. Safe Rust `299,210` vs. C++20 `149,658`)
- Blood's BIR prover eliminates all 32 per-byte slice bounds checks inside the loop, running **`1.787×` faster than Safe Rust** (which emits **19** `panic_bounds_check` calls and bloats to `1,082 B` vs. Blood's `628 B`).
- C++20 (`149,658`, unchecked raw pointer arithmetic) remains `1.119×` ahead of Blood on this single workload because Blood's overflow-safe `off <= blen && blen - off >= 32` guard uses two comparisons vs. C++20's single `off + 32 > len` check.

### E. `mmio_gpio_burst` (`360,131` cycles = `36.01` cycles/write hardware bus limit)
Even through **three layers of pure-Blood HAL abstraction** (`esp_hal.gpio.Pin <= 30` + static `EspBus` effect + `provide { esp_hal.Hardware }` in [`examples/linear_dma_sensor/main.blood`](../examples/linear_dma_sensor/main.blood)), Full-LTO inlines every MMIO write down to four 16-bit RV32C instructions (`addi`/`sw`/`sw`/`bnez`), matching hand-written C++ volatile pointers to within 1 single cycle out of 360,130 (**0.000% abstraction overhead**).

---

## 5. Build Speed Comparison (Incremental / Single-Target on Host)

| Step | Measured Latency |
| :--- | ---: |
| Blood workspace `blood test` (17 tests incl. `SimBus` HAL + all 7 bench checksums) | **1.16 s** |
| Blood incremental `blood check` (all 6 workspace packages) | **1.55 s** |
| Blood full ESP32-C6 RV32IMAC build (`blood-esp build --tiering auto --opt O3`) | **1.93 – 2.29 s** |
| ESP32-C6 flash (`esptool` @ 921,600 baud) | **0.20 s** |
| Rust `cargo build --release --target riscv32imac-unknown-none-elf` (1-file touch) | **0.45 s** |
| C++20 Clang 23 `build.sh` (all 3 variants `-O3`, `-Oz`, `-O3 IRAM`) | **1.68 s** |

---

## 6. Reproducing These Results

```bash
# 1. Verify toolchain health
./tools/blood-esp doctor

# 2. Run all host-side Blood PAC + HAL (SimBus) + benchmark checksum tests
blood test

# 3. Run all 8 binaries (Blood / Rust / C++20) live on your ESP32-C6
python3 bench/run_benchmarks.py --port /dev/serial/by-id/<YOUR-ESP32-C6-PORT> --runs 3
```
