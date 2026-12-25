# `blood-esp` Architecture: How Blood Outperforms C++ and Rust on ESP32-C6

## 1. Why a Naive LLVM Port Cannot Beat C++ or Rust

Blood, Clang C++, and `rustc` all lower to **LLVM**. Simply emitting naïve LLVM IR for `riscv32imac-unknown-none-elf` will *never* beat Clang `-O3` or `rustc --release`—worse, four stock host defaults in Blood would actively lose on a 32-bit MCU:

1. **Host slab runtime bloat (`~202 KiB` per thread)** vs. ESP32-C6's `512 KiB` total HP SRAM.
2. **Function `align 64` padding** (tuned for x86-64/ARM64 64B L1I cache lines) wasting Flash & I-cache lines on RV32C 16-bit compressed instructions.
3. **Frame-pointer preservation (`"frame-pointer"="non-leaf"`)** costing a precious callee-saved register (`s0`) on RV32.
4. **Missing bare-metal primitives** (`volatile` MMIO, `@section`, CSRs, compact traps).

`blood-esp` solves **all four** in a two-layer architecture:

- **Layer 1 (Works Today with Stock `blood 0.0.23`):** `compiler/ir_pipeline/retarget_rv32.py` consumes Blood's 32-bit freestanding IR (`--emit ir --target wasm32-unknown-unknown`, *after* Blood's full typechecker, ownership checker, linear-type verifier, static effect monomorphizer, and BIR static proof-elision pass!), retargets to `riscv32-unknown-none-elf`, replaces the 97 KB wasm runtime with a `< 64 B` static runtime (`compiler/rt/blood_rt_embedded.c`), Full-LTO-inlines RV32IMAC volatile MMIO & CSR intrinsics (`compiler/rt/esp_intrinsics.c`), and runs **Automatic Hot-IRAM / Cold-Flash Tiering** with cross-tier inline protection.
- **Layer 2 (Native Upstream Blood Compiler Support):** Concrete, tested patches and RFCs in `compiler/upstream_patches/` and `docs/upstream-rfcs/` bringing `riscv32imc` / `riscv32imac` / `riscv32imafc-unknown-none-elf`, `TargetRuntime.EmbeddedFreestanding`, `volatile` MMIO, `@section`, and compact 32-bit embedded ABI directly into `anomalyco/blood`.

---

## 2. The Five Structural Advantages Over C++ & Rust on ESP32-C6

### Advantage 1: BIR Static Proof Elision (Beats Safe Rust on Bounds-Check Overhead & Flash Size)
Safe Rust retains runtime slice bounds checks (`core::panicking::panic_bounds_check`) in `--release` whenever LLVM cannot discharge an index locally—inflating `.text`, thrashing ESP32-C6's 32 KB shared XIP cache, and forcing embedded Rust developers into `unsafe { get_unchecked() }`.

Blood runs its deterministic, zero-SMT **BIR Prover** (`compiler/prove/`) *before* LLVM IR generation. For loops bounded by slice lengths (`for i in 0..buf.len()`) and preconditions (`requires`), Blood emits **zero bounds-check branches and zero trap calls** in 100% safe, zero-`unsafe` Blood code.

### Advantage 2: Automatic Hot-IRAM (`-O3`) / Cold-Flash (`-Oz`) Tiering with Cross-Tier Protection
ESP32-C6's dominant real-world bottleneck is **QSPI Flash XIP cache misses** (32 KB shared L1 cache over 80 MHz QSPI Flash) versus **zero-wait-state 160 MHz HP SRAM (`0x40800000`)**.

- C++ (ESP-IDF) and Rust (`esp-hal`) default to placing all user code in Flash XIP unless every function is manually tagged `IRAM_ATTR` / `#[ram]`.
- `blood-esp` statically partitions every Blood function:
  - **Hot compute loops & ISRs** -> `.iram1.text` at **`-O3`**, `align 4`, `frame-pointer=none`, and **protected against cross-tier inlining** into `.flash.text` callers (so LLVM never accidentally drags a hot loop back out into Flash!).
  - **Cold paths** (`main`, init, UART/logging, error/trap handlers) -> `.flash.text` at **`optsize minsize` (`-Oz`)**, `align 2` (maximizing 16-bit RV32C code density).

### Advantage 3: Guaranteed `noalias` Without Lifetime Annotations (Beats Idiomatic C++)
Idiomatic C++ pointers (`int32_t* out, const int32_t* in, const int32_t* coeff`) alias by default, forcing reloads across writes unless every function is manually littered with `__restrict__`. Blood's lexical ownership (`mut` exclusivity) automatically emits `noalias readonly nocapture` on slice parameters in LLVM IR—giving LLVM full register promotion and loop vectorization/unrolling without Rust's lifetime parameter syntax.

### Advantage 4: Static Effect Monomorphization + Full-LTO Hardware Inlining (Zero Abstraction Cost)
Hardware peripherals are modeled as typed Blood `service`s (`needs { EspBus }`) resolved statically via `provide { Hardware }` on silicon and `provide { SimBus }` in host `blood test`. Through exact RV32 target-feature parity between Blood IR and `esp_intrinsics.ll`, Full-LTO inlines `EspBus.write32` and `EspBus.read_cycles` down to single compressed instructions:

```asm
408001be: 167d  addi  a2, a2, -0x1   ; 16-bit RV32C
408001c0: c594  sw    a3, 0x8(a1)    ; 16-bit RV32C GPIO_OUT_W1TS
408001c2: c5d4  sw    a3, 0xc(a1)    ; 16-bit RV32C GPIO_OUT_W1TC
408001c4: fe6d  bnez  a2, 0x408001be ; 16-bit RV32C
```

### Advantage 5: True `linear` Types for DMA + Zero-Heap Budgets (`@budget`)
Rust's type system is *affine*, not *linear*: `core::mem::forget(dma_future)` compiles safely and can leave an ESP32 GDMA channel scribbling over freed stack memory. Blood's **`linear struct DmaTransfer`** makes forgetting an in-flight DMA transfer a **compile-time error**—every transfer *must* be consumed via `wait_complete(move tx)` or `cancel(move tx)`. Combined with `@budget(max_heap_allocs: 0)` in host test wrappers and `< 64 B` static runtime RAM, embedded firmware gets strict compile-time resource guarantees.

---

## 3. Memory Map (`compiler/rt/esp32c6.ld`)

| Region | Address Range | Contents |
| :--- | :--- | :--- |
| **DROM (Flash XIP)** | `0x42000020 ..` | `esp_app_desc_t` (`0xABCD5432`, 256 B) + `.flash.rodata` |
| **IROM (Flash XIP)** | `0x42010020 ..` | Cold Blood code (`.flash.text`, `-Oz`), UART/trap handlers |
| **IRAM (HP SRAM)** | `0x40800000 ..` | 256B-aligned `mtvec` vector table, `_start`, Hot-IRAM Blood kernels (`-O3`, 0 wait states!) |
| **DRAM (HP SRAM)** | after `.iram1.text` | `.dram0.data`, `.dram0.bss`, 16 KB `.dram0.arena` (zero-fragmentation bump arena), downward stack from `0x4086E000` |
| **ESP32-C6 ROM** | `0x40000000 ..` | Official ROM `ets_printf`, `uart_tx_one_char`, `ets_delay_us`, `Cache_Invalidate_ICache_Items` |
