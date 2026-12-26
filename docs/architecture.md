# `blood-esp` Architecture

## 1. Motivation and Pipeline Design

Blood, Clang C++, and `rustc` all lower to **LLVM**. Simply emitting naïve LLVM IR for `riscv32-unknown-none-elf` inherits host defaults that do not fit a 32-bit MCU:

1. **Host slab runtime (~202 KiB per thread)** vs. ESP32-C6's `512 KiB` total HP SRAM.
2. **Function `align 64` padding** (tuned for 64 B desktop cache lines) wasting Flash and I-cache lines on 16-bit RV32C code.
3. **Frame-pointer preservation (`"frame-pointer"="non-leaf"`)** consuming callee-saved register `s0` on RV32.
4. **Missing bare-metal primitives** (`volatile` MMIO, `@section`, CSRs, compact traps).

`blood-esp` addresses these in two layers:

- **Layer 1 (Works Today with Stock `blood 0.0.23` / `0.0.24`):** `compiler/ir_pipeline/retarget_rv32.py` consumes Blood's 32-bit freestanding IR (`--emit ir --target wasm32-unknown-unknown`, after Blood's typechecker, ownership checker, linear-type verifier, static effect monomorphizer, and BIR static prover), retargets it to `riscv32-unknown-none-elf`, enforces a scalar/pointer C FFI ABI subset, replaces the wasm runtime with a minimal static runtime (`compiler/rt/blood_rt_embedded.c`), Full-LTO-inlines RV32IMAC volatile MMIO & CSR intrinsics (`compiler/rt/esp_intrinsics.c`), and applies Hot-IRAM / Cold-Flash section placement with cross-tier inline protection and LLVM IR verification (`opt -passes=verify`).
- **Layer 2 (Upstream Blood Compiler Patches & RFCs):** Prototype patches and RFCs in `compiler/upstream_patches/` and `docs/upstream-rfcs/` for native RISC-V32 targets, `TargetRuntime.EmbeddedFreestanding`, `volatile` MMIO, `@section`, and compact embedded layouts in `anomalyco/blood`.

---

## 2. Key Design Properties

### 1. BIR Static Proof Elision
Blood runs its deterministic, zero-SMT BIR prover (`compiler/prove/`) before LLVM IR generation. For loops bounded by slice lengths (`for i in 0..buf.len()`) and `requires` contracts, Blood emits zero inner bounds-check branches without dropping into `unsafe`. (Safe Rust can also eliminate bounds checks using fixed-size array refs like `&[u32; 256]` and `chunks_exact`, which our benchmark suite measures explicitly alongside the baseline slice variant.)

### 2. Automatic Hot-IRAM / Cold-Flash Placement
ESP32-C6 executes Flash code over an 80 MHz QSPI XIP cache (32 KB shared L1) while HP SRAM (`0x40800000`) runs at zero wait states. `retarget_rv32.py` places hot user compute loops and their non-cold callees in `.iram1.text` (protected with `noinline` from being pulled back into cold Flash callers) while keeping `main`, init, UART, and trap handlers in `.flash.text` with `optsize minsize`.

### 3. Guaranteed `noalias` Without Lifetime Annotations
Blood's lexical ownership (`mut` exclusivity) emits `noalias readonly nocapture` on slice parameters in LLVM IR, enabling register promotion of filter coefficients without manual C++ `__restrict__` or Rust lifetime syntax.

### 4. Static Effect Monomorphization + Full-LTO Hardware Inlining
Hardware peripherals are modeled as typed Blood `service`s (`needs { esp_hal.EspBus }`) resolved statically via `provide { esp_hal.Hardware }` on chip and `provide { esp_hal.SimBus }` in host `blood test`, collapsing to single RV32C `sw`/`lw`/`csrr` instructions under Full-LTO.

### 5. Linear DMA Transfer Handles and Zero-Heap Budgets
Blood's `linear struct DmaTransfer` enforces at compile time (`linear_not_consumed`) that every control-flow path consumes a transfer handle via `wait_complete(move tx)` or `cancel(move tx)`. (Note: the current prototype enforces handle consumption only; full DMA memory safety additionally requires exclusive channel tokens and owned/pinned buffer storage.) Combined with `@budget(max_heap_allocs: 0)` in host test wrappers, hot paths are verified heap-free.

---

## 3. Memory Map (`compiler/rt/esp32c6.ld`)

Note: Flashing a bare-metal application image at `0x10000` assumes a compatible ESP32-C6 second-stage bootloader and partition table are already installed in flash (standard on factory/ESP-IDF ESP32-C6 boards).

| Region | Address Range | Contents |
| :--- | :--- | :--- |
| **DROM (Flash XIP)** | `0x42000020 ..` | `esp_app_desc_t` (`0xABCD5432`, 256 B) + `.flash.rodata` |
| **IROM (Flash XIP)** | `0x42010020 ..` | Cold Blood code (`.flash.text`), UART/trap handlers |
| **IRAM (HP SRAM)** | `0x40800000 ..` | 256B-aligned `norvc` `mtvec` vector table, `_start`, Hot-IRAM Blood kernels |
| **DRAM (HP SRAM)** | after `.iram1.text` | `.dram0.data`, `.dram0.bss`, 8 KB `.dram0.heap`, 8 KB `.dram0.arena`, downward stack from `0x4086E000` |
| **ESP32-C6 ROM** | `0x40000000 ..` | ROM `ets_printf`, `uart_tx_one_char`, `ets_delay_us`, `Cache_Invalidate_ICache_Items` |
