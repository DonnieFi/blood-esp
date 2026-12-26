# ESP32-C6 Hardware-in-the-Loop Benchmark Report (`blood-esp`)

*(Auto-generated from [`results/raw/esp32c6_bench_results.json`](raw/esp32c6_bench_results.json) by [`bench/generate_report.py`](../bench/generate_report.py).)*

- **Measured Silicon:** Physical ESP32-C6 (QFN40, rev v0.2), 160 MHz HP RV32IMAC core, 16 MB QSPI Flash (DIO 80 MHz), 512 KB HP SRAM.
- **Toolchains:** `blood 0.0.24 (store vintage #e480e909)` (sound default pipeline, no experimental Compact-32), `rustc 1.99.0 (b940084d7 2026-09-28)`, `clang version 23.1.8 (Fedora 23.1.8-2.fc45)`, `esptool v5.5.0`.
- **Methodology:** All 11 binaries share `compiler/rt/` startup, 160 MHz PLL setup, `CSR_PCCR_MACHINE` (`0x7e2`) hardware cycle counter, `Cache_Invalidate_ICache_Items`, and `esp32c6.ld`. Each binary was flashed and reset 3 times (231 total silicon measurements); all 7 reference checksums were verified bit-for-bit on every run.

---

## 1. Summary: Steady-State Throughput vs. Cold-Cache Latency

Steady-state geometric mean covers the 6 warm/throughput workloads (`crc32_slice`, `telemetry_parse`, `dsp_fir_q15`, `mmio_gpio_burst`, `sm_warm`, `fnv1a_4k`), separating language/compiler codegen from the Flash-vs-IRAM cold-cache penalty (`sm_cold`). Values `> 1.000x` mean the left-hand Blood variant is faster.

| Comparison | Steady-State Geomean (6 workloads) | `sm_cold` Ratio | All-7 Geomean |
| --- | ---: | ---: | ---: |
| Blood `auto` (IRAM) vs. Rust Safe baseline (`rust_o3`, Flash) | 1.232x | 1.812x | 1.302x |
| Blood `auto` (IRAM) vs. Rust Safe optimized (`rust_opt_o3`, Flash) | 1.009x | 1.797x | 1.095x |
| Blood `auto` (IRAM) vs. Rust Safe optimized (`rust_opt_iram`, IRAM) | 1.012x | 1.005x | 1.011x |
| Blood `auto` (IRAM) vs. C++20 idiomatic (`cpp_o3`, Flash) | 1.002x | 1.751x | 1.085x |
| Blood `auto` (IRAM) vs. C++20 idiomatic (`cpp_o3_iram`, IRAM) | 1.006x | 0.979x | 1.002x |
| Blood `auto` (IRAM) vs. C++20 tuned (`cpp_o3_restrict_iram`, `__restrict__` + IRAM) | 0.971x | 0.976x | 0.972x |
| Blood `flash` (Flash) vs. Rust Safe baseline (`rust_o3`, Flash) | 1.221x | 1.007x | 1.188x |
| Blood `flash` (Flash) vs. Rust Safe optimized (`rust_opt_o3`, Flash) | 0.999x | 0.999x | 0.999x |
| Blood `flash` (Flash) vs. C++20 idiomatic (`cpp_o3`, Flash) | 0.993x | 0.973x | 0.990x |

---

## 2. Exact Hardware Cycle Medians (`-O3` Variants, 160 MHz)

Lower is better (`160 cycles = 1.000 us`). Bold marks the lowest median in each row.

| Workload | Blood `auto` | Blood `flash` | Rust `o3` | Rust `opt_o3` | Rust `opt_iram` | C++ `o3` | C++ `o3_iram` | C++ `restrict_iram` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `crc32_slice (10x4 KB)` | **450,846** | 452,970 | 493,516 | 452,284 | 453,650 | 451,972 | 495,477 | 453,678 |
| `telemetry_parse (20x64 fr)` | 184,984 | 190,360 | 299,374 | 165,889 | 166,478 | **149,411** | 154,263 | 153,132 |
| `dsp_fir_q15 (10x512x16)` | 323,506 | 327,580 | 470,768 | **321,132** | 325,464 | 355,760 | 369,567 | 331,555 |
| `mmio_gpio_burst (10k writes)` | 360,113 | 360,226 | 360,377 | 360,401 | 360,127 | 360,079 | **360,066** | **360,066** |
| `sm_warm (10x128 pkts)` | 429,702 | 433,648 | 436,614 | 433,028 | 434,339 | **419,075** | 424,502 | 421,969 |
| `fnv1a_4k (20x4 KB)` | **491,900** | 493,104 | 657,304 | 575,279 | 575,097 | 574,368 | 492,939 | 492,979 |
| `sm_cold (post I-cache inv)` | 44,555 | 80,144 | 80,720 | 80,056 | 44,756 | 78,006 | 43,622 | **43,469** |

### Size-Optimized (`-Oz`) Variants

| Workload | Blood `oz` | Rust `oz` | C++ `oz` |
| --- | ---: | ---: | ---: |
| `crc32_slice (10x4 KB)` | 534,252 | **492,637** | 532,937 |
| `telemetry_parse (20x64 fr)` | **168,208** | 288,219 | 286,390 |
| `dsp_fir_q15 (10x512x16)` | **817,034** | 1,230,279 | 891,672 |
| `mmio_gpio_burst (10k writes)` | 380,310 | 380,252 | **380,144** |
| `sm_warm (10x128 pkts)` | 553,601 | 488,392 | **482,827** |
| `fnv1a_4k (20x4 KB)` | 574,810 | **574,276** | 655,858 |
| `sm_cold (post I-cache inv)` | 83,634 | 75,612 | **74,293** |

---

## 3. Code Size, SRAM, Bounds Checks, and Artifact Integrity

Kernel bounds-check count inspects the 10 timed benchmark functions (`llvm-objdump -d`); whole-image bounds checks include wrapper/setup code. Blood kernels emit 0 inner bounds checks (with 3 one-time entry `requires` precondition checks on `crc32_compute`, `dsp_fir_q15_kernel`, and `run_sm_pass`) and bound slice lengths via `requires len <= 0xFFFF_FFFF` with `u32` loop counters to avoid RV32 64-bit induction overhead cleanly without unsound IR narrowing (raw `u64` loops without that pattern measure 860,466 cycles on `crc32_slice` and 1,229,201 on `fnv1a_4k`). Static `.dram0.bss` reflects C++/Rust placing benchmark arrays statically (~13.5 KB) while Blood allocates each workload's working buffers (~4–5 KB peak) on the stack; all variants share the same linker-reserved `.dram0.heap` (8 KB) + `.dram0.arena` (8 KB) pool.

| Variant | `.flash.text` | `.iram1.text` | Total Code | `.flash.rodata` (+appdesc) | `.dram0.bss` | Kernel Bounds Calls | Total Bounds Calls | Max Run Jitter (cyc) | ELF SHA-256 (short) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `blood_auto` | 2,928 B | 10,008 B | 12,936 B | 800 B | 0 B | 0 | 7 | 0 | `e046c2019b71` |
| `blood_flash` | 11,968 B | 704 B | 12,672 B | 800 B | 0 B | 0 | 7 | 40 | `b7acc8ec8b65` |
| `blood_oz` | 9,736 B | 604 B | 10,340 B | 800 B | 0 B | 0 | 9 | 0 | `ab9a95c1d58c` |
| `rust_o3` | 11,532 B | 712 B | 12,244 B | 1,856 B | 13,504 B | 26 | 26 | 0 | `b6fd55552f1a` |
| `rust_oz` | 7,912 B | 644 B | 8,556 B | 944 B | 13,504 B | 24 | 24 | 0 | `74eb2f979f78` |
| `rust_opt_o3` | 10,612 B | 712 B | 11,324 B | 1,856 B | 13,504 B | 0 | 0 | 124 | `f4987a49b016` |
| `rust_opt_iram` | 3,840 B | 7,484 B | 11,324 B | 1,872 B | 13,504 B | 0 | 0 | 0 | `a58bfcfa34f1` |
| `cpp_o3` | 10,524 B | 528 B | 11,052 B | 1,712 B | 13,504 B | 0 | 0 | 0 | `b51315d59074` |
| `cpp_oz` | 6,248 B | 548 B | 6,796 B | 944 B | 13,504 B | 0 | 0 | 0 | `18fc5d54120d` |
| `cpp_o3_iram` | 4,352 B | 7,176 B | 11,528 B | 1,712 B | 13,504 B | 0 | 0 | 0 | `e1a513ca7abb` |
| `cpp_o3_restrict_iram` | 4,480 B | 7,204 B | 11,684 B | 1,712 B | 13,504 B | 0 | 0 | 0 | `b4ecdc0a41a1` |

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
