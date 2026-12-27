# Upstream Blood Compiler Patches for Bare-Metal ESP32 (RISC-V32)

These patches target upstream [`anomalyco/blood`](https://github.com/anomalyco/blood) (`dev` branch) and add first-class bare-metal 32-bit RISC-V targets (`esp32c3`, `esp32c6`, `esp32p4`), normalized `riscv32-unknown-none-elf` LLVM IR emission with default ISA `target-features`, in-process `libLLVM` RISC-V target registration, Clang-23-verified RISC-V ILP32 aggregate lowering, compact RVC (`align 2`) function placement, and a minimal (~124 B static RAM) embedded freestanding runtime.

## Upstream Base

- **Repository:** `https://github.com/anomalyco/blood.git`
- **Branch:** `dev`
- **Base Commit SHA:** `1e05ab6258cac855380ffc7f9d82e50a4030312d` (`fix(metrics): use log1p/expm1 for close exponential_buckets_range bounds (#8234)`)
- **Verified Toolchain:** `blood 0.0.25 (store vintage #e480e909)` + `llc` (LLVM 23.1.8 with `riscv32` backend)
- **Clean Apply Verified:** Both patches verified via `git apply --check` in order on a clean detached worktree at `1e05ab62`.
- **Remaining Follow-Ups (intentionally out of scope of this 2-patch series):**
  - Disabling `thread_local` / `@llvm.threadlocal.address.p0` across all 19 shard-emission files for single-core MCUs without startup `.tdata`/`.tbss` initialization (currently emits plain `thread_local`, which LLVM 23 lowers cleanly to local-exec `tp`-relative addressing).
  - Full compile-link-boot driver integration (`ld.lld` + custom linker script + `esptool elf2image`).

## Patches

1. **[`0001-riscv32-baremetal-targets.patch`](./0001-riscv32-baremetal-targets.patch)** (30 files, +311/-74 lines)
   - Adds `TargetArch.RiscV32` (`llvm_name() == "riscv32"`), `TargetOsKind.BareMetal`, `ParsedEnv.Elf`, `CAbi.RiscVIlp32`, and `TargetRuntime.EmbeddedFreestanding`.
   - Adds three canonical `TARGET_PROFILES` / `TARGET_SPECS` rows and `blood.drive_core.Target` constants:
     - `riscv32imc-unknown-none-elf` (`esp32c3` / `ESP32C3`, default features `+m,+c`)
     - `riscv32imac-unknown-none-elf` (`esp32c6` / `ESP32C6`, default features `+m,+a,+c`)
     - `riscv32imafc-unknown-none-elf` (`esp32p4` / `ESP32P4`, default features `+m,+a,+f,+c`)
   - Separates canonical Blood target triple (`TargetProfile.triple()`) from normalized LLVM backend triple (`TargetProfile.llvm_triple() == "riscv32-unknown-none-elf"`) and default ISA features (`TargetProfile.llvm_default_features()`), wired through `ir.blood`, `llvm_unit_entry.blood`, `decls.blood`, `sigs.blood`, and `libllvm.blood` (static relocation mode on bare-metal targets, `"frame-pointer"="none"`, no guard-page stack probes).
   - Sets exact LLVM data layout `e-m:e-p:32:32-i64:64-n32-S128`, `PtrWidth.B32`, ELF object format with COMDAT, omitted blame section (compact blame IDs), Clang-23-verified RISC-V ILP32 C aggregate ABI (`riscv_ilp32_agg`: `i8`/`i16`/`i24`/`i32` for 1–4 B, `[2 x i32]` for 5–7 B and `< 8`-byte aligned 8 B, `i64` for 8-byte aligned 8 B, indirect `ptr`/`sret` for `> 8` B), and RV32 volatile access width gating (`U8`/`U16`/`U32` allowed, `U64` refused).
   - Registers `LlvmArch.RISCV` (`LLVMInitializeRISCV{TargetInfo,Target,TargetMC,AsmPrinter,AsmParser}`) in `compiler/emit/libllvm/load.blood`.
   - Updates exhaustive target tables and tests (`target_spec_tests.blood`, `target_profile_tests.blood`, `target_tests.blood`, `volatile_tests.blood`).

2. **[`0002-embedded-freestanding-rt-and-align.patch`](./0002-embedded-freestanding-rt-and-align.patch)** (7 files, +550/-13 lines)
   - Adds `loop_align_for(target, looped)` in `compiler/llvm/ir.blood`, emitting `align 2` on embedded freestanding RISC-V targets (preserving 16-bit RVC code density instead of `align 64` cache-line padding) while keeping `align 64` byte-for-byte on desktop/Wasm targets.
   - Extends Release-mode compact trap sites (`@__blood_trap_*_id`) to all freestanding targets (`compiler/llvm/body/wasm.blood`).
   - Adds `compiler/llvm/runtime/embedded.blood` (wired into `write_unit_runtime` in `compiler/llvm/llvm_unit_rt.blood`): emits a minimal ~124 B static-RAM bare-metal runtime with normalized `riscv32-unknown-none-elf` triple, default ISA `target-features`, `"frame-pointer"="none"`, alignment-honoring C11 `aligned_alloc`/`free` (`>= 16` B, power-of-2 checked, size rounded up), `@__blood_arena_drops` matching `RT_SIGS`, zero 202 KiB host slab cache, zero WASI/POSIX libc assumptions, zero `align 64`, and all traps forwarding `(kind: i32, fn_id: i32, expr_id: i32)` to external board hook `@__blood_embedded_trap`.
   - Adds `compiler/llvm/llvm_riscv32_tests.blood` covering target profiles, Clang-23-verified `CAbi.RiscVIlp32` aggregate classification across 0–12 B, RV32 IR emission, embedded runtime invariants, and live native `llc -O2 -filetype=obj` compilation (with **zero** `-mtriple` or `-mattr` CLI overrides) for the RV32IMAC shard and all three `esp32c3`/`esp32c6`/`esp32p4` runtimes.

## How to Apply

```bash
git clone --depth 1 --branch dev https://github.com/anomalyco/blood.git blood-upstream
cd blood-upstream
git am /path/to/blood-esp/compiler/upstream_patches/0001-riscv32-baremetal-targets.patch
git am /path/to/blood-esp/compiler/upstream_patches/0002-embedded-freestanding-rt-and-align.patch
```

(Alternatively, `git apply` both patches in order.)

## Verification Results

Run inside the patched `anomalyco/blood` checkout (`1e05ab62`) with `blood 0.0.25`:

```text
$ blood check compiler/emit/libllvm.blood && blood check compiler/llvm/runtime/embedded.blood
ok: check
ok: check

$ blood test compiler/codegen/target_spec_tests.blood
ok listed=0 picked=3 executed=3 passed=3 failed=0 skipped=0 refused=0

$ blood test compiler/llvm/target_profile_tests.blood
ok listed=0 picked=7 executed=7 passed=7 failed=0 skipped=0 refused=0

$ blood test compiler/drive_core/target_tests.blood
ok listed=0 picked=14 executed=14 passed=14 failed=0 skipped=0 refused=0

$ blood test compiler/llvm/volatile_tests.blood
ok listed=0 picked=8 executed=7 passed=8 failed=0 skipped=0 refused=0 cached=1

$ blood test compiler/llvm/llvm_riscv32_tests.blood
ok listed=0 picked=4 executed=4 passed=4 failed=0 skipped=0 refused=0
```

All **36/36** tests pass, including live `llc -O2 -filetype=obj` lowering of emitted shard IR and all three embedded runtime units directly from their emitted `target triple = "riscv32-unknown-none-elf"` and `"target-features"` headers with no CLI overrides.

## Companion RFCs

- [`docs/upstream-rfcs/001-riscv32-target-profile.md`](../../docs/upstream-rfcs/001-riscv32-target-profile.md)
- [`docs/upstream-rfcs/002-embedded-freestanding-rt.md`](../../docs/upstream-rfcs/002-embedded-freestanding-rt.md)
- [`docs/upstream-rfcs/003-volatile-mmio-and-sections.md`](../../docs/upstream-rfcs/003-volatile-mmio-and-sections.md)
- [`docs/upstream-rfcs/004-compact-32bit-and-iram-tiering.md`](../../docs/upstream-rfcs/004-compact-32bit-and-iram-tiering.md)
