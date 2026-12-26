# ESP32-C6 Hardware-in-the-Loop Benchmark Report (`blood-esp`)

*(Auto-generated from [`results/raw/esp32c6_bench_results.json`](raw/esp32c6_bench_results.json) by [`bench/generate_report.py`](../bench/generate_report.py).)*

- **Measured Silicon:** Physical ESP32-C6 (QFN40, rev v0.2), 160 MHz HP RV32IMAC core, 16 MB QSPI Flash (DIO 80 MHz), 512 KB HP SRAM.
- **Toolchains:** `blood 0.0.24 (store vintage #e480e909)` (`opt -passes=default<O3>` / `default<O2>` + `optsize minsize` on cold/Oz functions), `rustc 1.99.0 (b940084d7 2026-09-28)` (`-C lto=fat`), `clang version 23.1.8 (Fedora 23.1.8-2.fc45)` (`clang++ -emit-llvm` + `llvm-link` + `clang -O3`/`-Oz` bitcode LTO), `esptool v5.5.0`.
- **Provenance:** Git revision `d57ab82` (timestamp `2026-12-26T21:07:38Z`, partial_merge=`False`).
- **Methodology:** All 11 binaries share `compiler/rt/` startup, 160 MHz PLL setup, `CSR_PCCR_MACHINE` (`0x7e2`) hardware cycle counter, `Cache_Invalidate_ICache_Items`, and `esp32c6.ld`. Each binary was flashed and reset 3 times (231 total silicon measurements); all 7 reference checksums were verified bit-for-bit on every run.

---

## 1. Summary: Steady-State Throughput vs. Cold-Cache Latency

Steady-state geometric mean covers the 6 warm/throughput workloads (`crc32_slice`, `telemetry_parse`, `dsp_fir_q15`, `mmio_gpio_burst`, `sm_warm`, `fnv1a_4k`), separating language/compiler codegen from the Flash-vs-IRAM cold-cache penalty (`sm_cold`). Values `> 1.000x` mean the left-hand Blood variant is faster.

| Comparison | Steady-State Geomean (6 workloads) | `sm_cold` Ratio | All-7 Geomean |
| --- | ---: | ---: | ---: |
| Blood `auto` (IRAM) vs. Rust Safe baseline (`rust_o3`, Flash) | 1.346x | 1.810x | 1.404x |
| Blood `auto` (IRAM) vs. Rust Safe optimized (`rust_opt_o3`, Flash) | 1.009x | 1.798x | 1.095x |
| Blood `auto` (IRAM) vs. Rust Safe optimized (`rust_opt_iram`, IRAM) | 1.018x | 1.005x | 1.016x |
| Blood `auto` (IRAM) vs. C++20 idiomatic (`cpp_o3`, Flash) | 1.003x | 1.753x | 1.086x |
| Blood `auto` (IRAM) vs. C++20 idiomatic (`cpp_o3_iram`, IRAM) | 1.007x | 0.982x | 1.003x |
| Blood `auto` (IRAM) vs. C++20 tuned (`cpp_o3_restrict_iram`, `__restrict__` + IRAM) | 0.971x | 0.973x | 0.972x |
| Blood `flash` (Flash) vs. Rust Safe baseline (`rust_o3`, Flash) | 1.333x | 1.006x | 1.280x |
| Blood `flash` (Flash) vs. Rust Safe optimized (`rust_opt_o3`, Flash) | 0.999x | 1.000x | 0.999x |
| Blood `flash` (Flash) vs. C++20 idiomatic (`cpp_o3`, Flash) | 0.993x | 0.974x | 0.990x |

---

## 2. Exact Hardware Cycle Medians (`-O3` Variants, 160 MHz)

Lower is better (`160 cycles = 1.000 us`). Bold marks the lowest median in each row.

| Workload | Blood `auto` | Blood `flash` | Rust `o3` | Rust `opt_o3` | Rust `opt_iram` | C++ `o3` | C++ `o3_iram` | C++ `restrict_iram` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `crc32_slice (10x4 KB)` | **450,846** | 452,970 | 493,326 | 452,268 | 453,686 | 452,288 | 495,290 | 453,857 |
| `telemetry_parse (20x64 fr)` | 184,984 | 190,360 | 299,237 | 165,889 | 172,252 | **149,599** | 154,283 | 153,200 |
| `dsp_fir_q15 (10x512x16)` | 323,506 | 327,580 | 796,402 | **320,962** | 325,078 | 355,658 | 369,637 | 331,519 |
| `mmio_gpio_burst (10k writes)` | 360,113 | 360,226 | 360,471 | 360,363 | 360,164 | 360,326 | 361,854 | **360,022** |
| `sm_warm (10x128 pkts)` | 429,702 | 433,648 | 437,683 | 433,018 | 434,365 | **419,023** | 424,488 | 421,917 |
| `fnv1a_4k (20x4 KB)` | **491,900** | 493,104 | 657,257 | 575,281 | 575,124 | 574,335 | 492,882 | 492,929 |
| `sm_cold (post I-cache inv)` | 44,555 | 80,144 | 80,628 | 80,130 | 44,782 | 78,090 | 43,768 | **43,369** |

### Size-Optimized (`-Oz`) Variants

| Workload | Blood `oz` | Rust `oz` | C++ `oz` |
| --- | ---: | ---: | ---: |
| `crc32_slice (10x4 KB)` | 534,252 | **492,456** | 532,966 |
| `telemetry_parse (20x64 fr)` | **168,208** | 287,432 | 286,407 |
| `dsp_fir_q15 (10x512x16)` | **817,034** | 1,148,412 | 891,685 |
| `mmio_gpio_burst (10k writes)` | 380,310 | 380,231 | **380,036** |
| `sm_warm (10x128 pkts)` | 553,601 | 490,655 | **482,841** |
| `fnv1a_4k (20x4 KB)` | 574,810 | **574,460** | 655,826 |
| `sm_cold (post I-cache inv)` | 83,634 | 76,172 | **74,120** |

---

## 3. Code Size, SRAM, Bounds Checks, and Artifact Integrity

Kernel bounds-check and `requires`-trap counts inspect the 10 timed benchmark functions (`llvm-objdump -d`); whole-image bounds checks include wrapper/setup code. `blood_auto` emits 0 inner kernel bounds checks and 3 one-time entry `requires` precondition trap calls across the 10 kernels, bounding slice lengths via `requires len <= 0xFFFF_FFFF` with `u32` loop counters to avoid RV32 64-bit induction overhead cleanly. Static `.dram0.bss` reflects C++/Rust placing benchmark arrays statically while Blood allocates each workload's working buffers on the stack; all variants share the same linker-reserved `.dram0.heap` (8 KB) + `.dram0.arena` (8 KB) pool.

| Variant | `.flash.text` | `.iram1.text` | Total Code | `.flash.rodata` (+appdesc) | `.dram0.bss` | Kernel Bounds | Kernel Requires | Total Bounds | Max Run Jitter (cyc) | ELF SHA-256 (short) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `blood_auto` | 2,280 B | 10,616 B | 12,896 B | 736 B | 0 B | 0 | 3 | 7 | 0 | `55b83e1c4b34` |
| `blood_flash` | 11,320 B | 1,316 B | 12,636 B | 736 B | 0 B | 0 | 3 | 7 | 0 | `e4d2ae128911` |
| `blood_oz` | 9,388 B | 912 B | 10,300 B | 736 B | 0 B | 0 | 3 | 9 | 3,436 | `b639c9f47b8a` |
| `rust_o3` | 11,876 B | 1,324 B | 13,200 B | 1,792 B | 13,504 B | 40 | 0 | 40 | 0 | `f170abe06f27` |
| `rust_oz` | 7,892 B | 1,256 B | 9,148 B | 880 B | 13,504 B | 24 | 0 | 24 | 0 | `4c54f5917614` |
| `rust_opt_o3` | 10,432 B | 1,324 B | 11,756 B | 1,808 B | 13,504 B | 0 | 0 | 0 | 0 | `689d5cfb7ace` |
| `rust_opt_iram` | 3,656 B | 8,096 B | 11,752 B | 1,808 B | 13,504 B | 0 | 0 | 0 | 0 | `9d6094a38e89` |
| `cpp_o3` | 10,252 B | 1,136 B | 11,388 B | 1,648 B | 13,504 B | 0 | 0 | 0 | 0 | `a80a9f472aec` |
| `cpp_oz` | 6,188 B | 856 B | 7,044 B | 880 B | 13,504 B | 0 | 0 | 0 | 0 | `2b6e62548b1a` |
| `cpp_o3_iram` | 4,080 B | 7,784 B | 11,864 B | 1,648 B | 13,504 B | 0 | 0 | 0 | 2,284 | `553decd43e10` |
| `cpp_o3_restrict_iram` | 4,204 B | 7,812 B | 12,016 B | 1,648 B | 13,504 B | 0 | 0 | 0 | 0 | `ea298fb0d532` |

---

## 4. Reproducing These Results

```sh
# 1. Build all 11 firmware variants (Blood, Safe Rust, C++20)
bash bench/blood_bench/build.sh
bash bench/rust_bench/build.sh
bash bench/cpp_bench/build.sh

# 2. Flash and measure all 11 variants on physical ESP32-C6 silicon
python3 bench/run_benchmarks.py --port /dev/serial/by-id/<YOUR-ESP32-C6-PORT> --runs 3

# 3. Regenerate this report and HTML chart directly from JSON
python3 bench/generate_report.py
```
