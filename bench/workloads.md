# ESP32-C6 3-Way Hardware Benchmark Suite Specification (`workloads.md`)

This document is the authoritative mathematical specification for the 3-way bare-metal ESP32-C6 benchmark suite comparing **Blood**, **Rust (`no_std`, 100% safe compute)**, and **C++20 (Clang 23)**.

All three languages link against the **exact same shared ESP32-C6 bare-metal runtime** (`compiler/rt/start.S`, `compiler/rt/esp_intrinsics.c`, `compiler/rt/blood_rt_embedded.c`, `compiler/rt/esp32c6.ld`), execute on the physical ESP32-C6 HP core at **160 MHz (`RV32IMAC`, 16 MB Flash XIP, 512 KB HP SRAM)**, measure cycles via `esp_read_cycles()` (`CSR_PCCR_MACHINE` = `0x7e2`), and report results via `esp_bench_report(name, cycles, checksum)`.

---

## 1. Reference Checksums (Triple-Verified: Python == C++20 == Rust)

Every workload produces a deterministic 32-bit unsigned hex checksum. Any implementation whose checksum differs by even a single bit is invalid.

| # | Report Name | Iterations | Expected Checksum | Primary Architectural Property Tested |
|---|---|---|---|---|
| 1 | `crc32_slice` | 10 × 4096 B | `0x2f245a0a` | Slice + 256-entry LUT bounds check elimination |
| 2 | `telemetry_parse` | 20 × 64 frames (2048 B) | `0x5655da5d` | Multi-offset zero-copy slice indexing & bounds proofs |
| 3 | `dsp_fir_q15` | 10 × 512 samples × 16 taps | `0x833d4c83` | `noalias` DSP loop optimization vs C++ pointer aliasing |
| 4 | `mmio_gpio_burst` | 5,000 pairs (10,000 writes) | `0x60093718` | Zero-overhead volatile MMIO (`extern service Mmio` + LTO) |
| 5a | `cold_flash_state_machine_cold` | 1 × 128 packets (post `esp_icache_invalidate`) | `0x44fdf96a` | Flash XIP cold I-cache misses vs Hot-IRAM `.iram1.text` |
| 5b | `cold_flash_state_machine_warm` | 10 × 128 packets (steady-state warm) | `0x3f3c345e` | Steady-state warm-cache execution baseline |
| 6 | `fnv1a_4k` | 20 × 4096 B | `0x0bd35dc5` | Tight byte-load + 32-bit multiply loop codegen on RV32IMAC |

---

## 2. Wire Output Format (UART0)

Every firmware binary MUST print the exact delimiter format below via `esp_uart_*` / `esp_bench_report`:

```text
=== BENCH_START lang=<lang> opt=<opt> ===
CPU_MHZ=160
BENCH:crc32_slice:<cycles>:0x2f245a0a
BENCH:telemetry_parse:<cycles>:0x5655da5d
BENCH:dsp_fir_q15:<cycles>:0x833d4c83
BENCH:mmio_gpio_burst:<cycles>:0x60093718
BENCH:cold_flash_state_machine_cold:<cycles>:0x44fdf96a
BENCH:cold_flash_state_machine_warm:<cycles>:0x3f3c345e
BENCH:fnv1a_4k:<cycles>:0x0bd35dc5
=== BENCH_DONE ===
```

Defined `<lang>` / `<opt>` tags for all 11 benchmark variants:
- `bench/blood_bench/build/blood_auto.bin` → `lang=blood opt=auto` (`-O3` Hot-IRAM / `-Oz` Cold-Flash)
- `bench/blood_bench/build/blood_flash.bin` → `lang=blood opt=flash` (`-O3` Flash-only)
- `bench/blood_bench/build/blood_oz.bin` → `lang=blood opt=Oz` (`-Oz` Flash-only)
- `bench/rust_bench/build/rust_o3.bin` → `lang=rust opt=O3` (Safe Rust baseline, Flash)
- `bench/rust_bench/build/rust_oz.bin` → `lang=rust opt=Oz` (Safe Rust baseline `-Oz`, Flash)
- `bench/rust_bench/build/rust_opt_o3.bin` → `lang=rust opt=O3_opt` (Safe Rust bounds-elided, Flash, aligned loops)
- `bench/rust_bench/build/rust_opt_iram.bin` → `lang=rust opt=O3_opt_iram` (Safe Rust bounds-elided, manual `.iram1.text`, aligned loops)
- `bench/cpp_bench/build/cpp_o3.bin` → `lang=cpp20 opt=O3` (C++20 bitcode-LTO, Flash)
- `bench/cpp_bench/build/cpp_oz.bin` → `lang=cpp20 opt=Oz` (C++20 bitcode-LTO `-Oz`, Flash)
- `bench/cpp_bench/build/cpp_o3_iram.bin` → `lang=cpp20 opt=O3_iram` (C++20 bitcode-LTO, manual `.iram1.text`)
- `bench/cpp_bench/build/cpp_o3_restrict_iram.bin` → `lang=cpp20 opt=O3_restrict_iram` (C++20 bitcode-LTO, `__restrict__`, manual `.iram1.text`, `-falign-loops=4`)

---

## 3. Fairness, Anti-DCE, and Anti-Constant-Folding Rules

1. **Runtime SRAM buffers**: All input/output buffers and lookup tables (`buf_4k[4096]`, `crc_table[256]`, `telem_buf[2048]`, `fir_a[528]`, `fir_b[528]`, `fir_coeff[16]`, `sm_pkts[512]`) are initialized deterministically in SRAM at runtime **before** starting the cycle timer. C++ and Rust place these arrays statically in `.dram0.bss` (~13.5 KB); Blood allocates each workload's working arrays on the HP SRAM stack (scoped per workload); all 11 binaries share the same linker-reserved `.dram0.heap` (8 KB) and `.dram0.arena` (8 KB) pools.
2. **Opaque slice/pointer/seed barriers**: Before entering each timed region, buffer pointers/slices, lengths, and initial seeds are passed through a compiler optimization barrier (`black_box` / inline asm `"+r"` with `"memory"` clobber) so LLVM/LTO **cannot** constant-fold lookup tables, FIR coefficients, buffer contents, or specialize kernels to fixed global addresses.
3. **`noinline` kernels & cross-iteration data dependency**: Every timed compute kernel is `noinline`, and every outer iteration feeds its output into the next iteration's input (or ping-pongs `fir_a`/`fir_b`), preventing loop hoisting or dead-store elimination.
4. **Arithmetic semantics**:
   - All `u32` arithmetic (`+`, `-`, `*`) is **wrapping modulo $2^{32}$**.
   - `rotl32(x, r) = (x << r) | (x >> (32 - r))` and `rotr32(x, r) = (x >> r) | (x << (32 - r))` for $r \in [1, 31]$.
   - All signed `i32` arithmetic (`temp_mc`, `dsp_fir_q15` accumulator) stays **strictly within signed 32-bit range** (zero signed overflow UB in C++, zero overflow traps in Blood), and `acc >> 15` is **arithmetic right shift** (two's complement floor shift).
5. **Memory ordering around cycle counter**: Place a compiler memory barrier immediately before and after `esp_read_cycles()` calls.

---

## 4. Detailed Workload Specifications

### Workload 1: `crc32_slice`
- **Setup (untimed)**:
  - `buf: [u8; 4096]`: for `i` in `0..4096`, `buf[i] = ((i * 37 + 13) & 0xFF) as u8`.
  - `table: [u32; 256]`: standard IEEE 802.3 reflected polynomial `0xEDB88320`:
    ```text
    for i in 0..256:
        c = i as u32
        for _ in 0..8:
            c = ((c >> 1) ^ 0xEDB88320) if (c & 1) != 0 else (c >> 1)
        table[i] = c
    ```
- **Kernel** (`noinline`, signature `(data: slice<u8>, table: slice<u32>, init: u32) -> u32`):
  ```text
  crc = init
  for i in 0..data.len():
      idx = (crc ^ (data[i] as u32)) & 0xFF
      crc = table[idx] ^ (crc >> 8)
  return crc ^ 0xFFFFFFFF
  ```
- **Timed Loop (`10` iterations)**:
  ```text
  state = 0xFFFFFFFF
  checksum = 0
  for iter in 0..10:
      c = crc32_compute(buf[0..4096], table[0..256], state)
      checksum = checksum ^ c
      state = c ^ 0xFFFFFFFF
  ```
  *(Sanity check: iteration 0 produces standard `zlib.crc32(buf)`.)*
- **Expected Checksum**: `0x2f245a0a`

---

### Workload 2: `telemetry_parse`
- **Frame Format (32 bytes, little-endian, 64 frames = 2048 bytes)**:
  | Offset | Size | Type | Field | Valid Constraint |
  |---|---|---|---|---|
  | `0` | 2 | `u16` | `magic` | `== 0xB10D` |
  | `2` | 2 | `u16` | `seq` | Strictly monotonic (`!has_prev || seq > last_seq`) |
  | `4` | 4 | `i32` | `temp_mc` | `[-40000, 125000]` |
  | `8` | 4 | `u32` | `pressure_pa` | `[80000, 120000]` |
  | `12` | 2 | `u16` | `humidity` | `<= 10000` |
  | `14` | 2 | `u16` | `flags` | Any |
  | `16` | 4 | `u32` | `ch0` | Any |
  | `20` | 4 | `u32` | `ch1` | Any |
  | `24` | 4 | `u32` | `ch2` | Any |
  | `28` | 4 | `u32` | `ch3` | Any |
- **Setup (untimed)**:
  For `f` in `0..64` at byte offset `off = f * 32`:
  - `magic = 0xDEAD` if `f % 17 == 5` else `0xB10D`
  - `seq = (f - 2) & 0xFFFF` if `f % 23 == 11` else `f + 100`
  - `temp_mc = 200000` if `f % 29 == 19` else `-20000 + (f as i32) * 1850`
  - `pressure_pa = 50000` if `f % 31 == 25` else `95000 + f * 310`
  - `humidity = 12000` if `f == 47` else `(f * 137 + 2500) % 10001`
  - `flags = (f * 3 + 1) & 0x0F`
  - `ch0 = f * 0x1021 + 0x1111`, `ch1 = f * 0x2043 + 0x2222`, `ch2 = f * 0x3065 + 0x3333`, `ch3 = f * 0x4087 + 0x4444`
  - Serialize all 10 fields little-endian into `telem_buf[off..off+32]`.
- **Kernel** (`noinline`, signature `(buf: slice<u8>, n_frames: usize, seed: u32) -> u32`):
  ```text
  digest = seed; last_seq = 0; has_prev = false; valid_count = 0
  for f in 0..n_frames:
      off = f * 32
      if off + 32 > buf.len(): break
      // Read all 10 little-endian fields via byte indexing buf[off + k]
      // Skip frame (continue) if any validation constraint fails
      last_seq = seq; has_prev = true; valid_count += 1
      t_u = (temp_mc + 40000) as u32
      sensor_mix = (ch0 * 3) + (ch1 * 5) + (ch2 * 7) + (ch3 * 11)   // wrapping u32
      frame_val = ((t_u * 17) + pressure_pa + (humidity * 31) + (flags * 257) + (seq * 13)) ^ sensor_mix
      digest = rotl32(digest, 5) + (frame_val ^ 0x9E3779B9)
  return digest ^ (valid_count * 0x85EBCA6B)
  ```
- **Timed Loop (`20` iterations)**:
  ```text
  acc = 0x12345678
  for iter in 0..20:
      acc = telemetry_parse_frames(telem_buf[0..2048], 64, acc ^ iter)
  ```
- **Expected Checksum**: `0x5655da5d`

---

### Workload 3: `dsp_fir_q15`
- **Setup (untimed)**:
  - `fir_coeff: [i32; 16]` in SRAM:
    `[384, 640, 1024, 1536, 2176, 2816, 3584, 4224, 4224, 3584, 2816, 2176, 1536, 1024, 640, 384]`
    *(Symmetric unity-gain Q15 low-pass filter: $\sum c_k = 32768$.)*
  - `fir_a: [i32; 528]`, `fir_b: [i32; 528]` in SRAM:
    ```text
    for i in 0..528:
        a = ((i * 197 + 41) % 32000) - 16000
        b = ((i * 733 + 113) % 16000) - 8000
        s = (a + b) >> 1      // bounded in [-12000, +11999]
        fir_a[i] = s
        fir_b[i] = s
    ```
    *(Peak accumulator $|acc| \le 12000 \times 32768 = 393{,}216{,}000 \ll 2^{31}$: zero overflow.)*
- **Kernel** (`noinline`):
  - C++20: `void dsp_fir_q15_kernel(int32_t* out, const int32_t* inp, const int32_t* coeff, size_t n)` for `cpp_o3`/`cpp_oz`/`cpp_o3_iram`, and with `__restrict__` on all three pointers for `cpp_o3_restrict_iram`.
  - Rust: `fn dsp_fir_q15_kernel(out: &mut [i32], inp: &[i32], coeff: &[i32])` for baseline (`rust_o3`/`rust_oz`), and fixed-array `coeff: &[i32; 16]` + `inp.windows(16)` for bounds-elided `opt-safe` (`rust_opt_o3`/`rust_opt_iram`).
  - Blood: `fn dsp_fir_q15_kernel(mut out: [i32], inp: [i32], coeff: [i32], n: u32)` (`noalias` via `mut`, entry `requires` bounds proof, `u32` loop induction).
  ```text
  for i in 0..n:   // n = 512
      acc: i32 = 0
      for k in 0..16:
          acc += inp[i + k] * coeff[k]
      out[i] = acc >> 15
  ```
- **Timed Loop (`10` cascaded ping-pong iterations)**:
  ```text
  for iter in 0..10:
      if (iter & 1) == 0:
          dsp_fir_q15_kernel(fir_b[0..512], fir_a[0..528], fir_coeff[0..16])
      else:
          dsp_fir_q15_kernel(fir_a[0..512], fir_b[0..528], fir_coeff[0..16])
  ```
- **Checksum (computed after stopping timer over `fir_a[0..512]`)**:
  ```text
  h = 0x811C9DC5
  for i in 0..512:
      h = (h ^ (fir_a[i] as u32)) * 0x01000193   // wrapping u32
  ```
- **Expected Checksum**: `0x833d4c83`

---

### Workload 4: `mmio_gpio_burst`
- **Target Hardware Registers (ESP32-C6)**:
  - `GPIO_OUT_W1TS_REG = 0x60091008`
  - `GPIO_OUT_W1TC_REG = 0x6009100C`
  - Value written: `1u32 << 2` (`0x00000004`, GPIO2 — output driver NOT enabled, so zero electrical side-effect).
- **Kernel** (`noinline`, `pairs = 5000` passed through opaque barrier):
  ```text
  for i in 0..pairs:
      write_volatile_u32(0x60091008, 4)
      write_volatile_u32(0x6009100C, 4)
  return (pairs * 2) ^ 0x60091008
  ```
  - C++20 uses raw `volatile uint32_t*`.
  - Rust uses `core::ptr::write_volatile`.
  - Blood uses `extern service Mmio` / `esp_mmio_write32` (inlined via Full-LTO to identical `sw` instructions).
- **Expected Checksum**: `0x60093718` (`10000 ^ 0x60091008`)

---

### Workload 5: `cold_flash_state_machine` (`_cold` & `_warm`)
- **Purpose**: A ~5.6 KB (`-O3`) 4-stage protocol/codec state machine (`~178` ESP32-C6 32-byte L1 I-cache lines) executed across 128 4-word packets.
- **Setup (untimed)**:
  - `sm_pkts: [u32; 512]` (128 packets × 4 `u32` words) generated by xorshift32 starting from `x = 0xC6B100D5`:
    ```text
    for i in 0..512:
        x ^= (x << 13); x ^= (x >> 17); x ^= (x << 5)
        sm_pkts[i] = x
    ```
- **4 Distinct `noinline` Stage Kernels** (exact per-arm formulas defined identically in `bench/cpp_bench/bench_main.cpp` and `bench/rust_bench/src/lib.rs`):
  1. `sm_stage1_classify(state, w0, w1, w2, w3) -> u32`: 16-way opcode dispatcher on `(w0 >> 4) & 0xF` (~1.37 KB).
  2. `sm_stage2_cipher(t1, w1, w2, w3) -> u32`: 8-mode protocol cipher suite on `t1 & 7` (4 rounds each: ChaCha-ARX, Speck-ARX, XTEA Feistel, Gimli SP-box, LEA ARX, SplitMix/Murmur, Simon bit-slice Feistel, Salsa quarter-rounds; ~2.45 KB).
  3. `sm_stage3_ecc_route(t2, w0, w2, w3) -> u32`: Parity syndrome calculation + 16-way routing/policy transform (~0.77 KB).
  4. `sm_stage4_compress_mac(t3, state, w0, w1) -> u32`: 2-round SipHash-inspired compression + 16-mode conditional MAC finalizer (~1.00 KB).
- **Packet Pass (`run_sm_pass(pkts, state) -> u32`, `noinline`)**:
  ```text
  s = state
  for p in 0..128:
      base = p * 4
      w0, w1, w2, w3 = pkts[base], pkts[base+1], pkts[base+2], pkts[base+3]
      t1 = sm_stage1_classify(s, w0, w1, w2, w3)
      t2 = sm_stage2_cipher(t1, w1, w2, w3)
      t3 = sm_stage3_ecc_route(t2, w0, w2, w3)
      s  = sm_stage4_compress_mac(t3, s, w0, w1)
  return s
  ```
- **Timed Runs**:
  - **`cold_flash_state_machine_cold`**: Call `esp_icache_invalidate()`, read `tc0 = esp_read_cycles()`, run **1 pass** `run_sm_pass(pkts, 0x2026C601)`, read `tc1 = esp_read_cycles()`.
    - **Expected Checksum**: `0x44fdf96a`
  - **`cold_flash_state_machine_warm`**: Immediately after cold pass (no cache invalidation), start `warm = 0x2026C601`, read `tw0 = esp_read_cycles()`, run **10 sequential passes** `warm = run_sm_pass(pkts, warm)`, read `tw1 = esp_read_cycles()`.
    - **Expected Checksum**: `0x3f3c345e`

---

### Workload 6: `fnv1a_4k`
- **Setup (untimed)**: Reuses `buf_4k[0..4096]` (`buf[i] = ((i * 37 + 13) & 0xFF) as u8`).
- **Kernel** (`noinline`, signature `(data: slice<u8>, init: u32) -> u32`):
  ```text
  h = init
  for i in 0..data.len():
      h = (h ^ (data[i] as u32)) * 0x01000193   // wrapping u32
  return h
  ```
- **Timed Loop (`20` iterations)**:
  ```text
  h = 0x811C9DC5
  for iter in 0..20:
      h = fnv1a_compute(buf_4k[0..4096], h ^ iter)
  ```
- **Expected Checksum**: `0x0bd35dc5`

---

## 5. Build Artifacts & Verified Measurements

All 11 Blood, Safe Rust, and C++20 ESP32-C6 flash images are built via `bench/{blood,rust,cpp}_bench/build.sh` and measured on physical ESP32-C6 silicon via `bench/run_benchmarks.py`. Exact section sizes, kernel bounds-check counts, ELF SHA-256 hashes, and hardware cycle medians are auto-generated directly from [`results/raw/esp32c6_bench_results.json`](../results/raw/esp32c6_bench_results.json) into [`results/esp32c6-hardware-report.md`](../results/esp32c6-hardware-report.md).
