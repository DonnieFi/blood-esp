# Upstream Blood Compiler Patches for Bare-Metal ESP32 (RISC-V32)

These patches target upstream [`anomalyco/blood`](https://github.com/anomalyco/blood) (`dev` branch) and add first-class bare-metal 32-bit RISC-V targets (`esp32c3`, `esp32c6`, `esp32p4`), in-process `libLLVM` RISC-V target registration, compact RVC (`align 2`) function placement, and a minimal (< 1 KiB static RAM) embedded freestanding runtime.

## Upstream Base

- **Repository:** `https://github.com/anomalyco/blood.git`
- **Branch:** `dev`
- **Base Commit SHA:** `856bb9c191729a25328182660baef236cba8e7e4` (`fix(bsqlite): gate FTS5 MATCH on PRAGMA trusted_schema = OFF (#6179)`)
- **Verified Toolchain:** `blood 0.0.23 (#304e45c1, store vintage #ce5d0f30)` + `llc` (LLVM 23.1.8 with `riscv32` backend)
- **Known Limitations (WIP Upstream Prototype):**
  - `0001` currently emits `riscv32im[a][f]c-unknown-none-elf` as the IR `target triple`; LLVM `llc` / `libLLVM` target lookup requires `riscv32-unknown-none-elf` with ISA extensions passed separately via `-mattr` / `"target-features"` (the included test passed `-mtriple=riscv32-unknown-none-elf` explicitly).
  - `blood 0.0.24` modified `compiler/codegen/target_profile.blood` (`+8/-5` lines in `bafc61c2`), so `0001` requires a small rebase when applying on `v0.0.24+`.
  - Follow-ups before upstream landing: verify 5–7 byte `CAbi.RiscVIlp32` aggregate layout against Clang (`[2 x i32]` vs `i40`/`i48`/`i56`), honor requested cell alignment in `embedded.blood`, disable TLS on single-core targets without startup TLS init, and wire `__blood_embedded_trap` into a full compile-link-boot integration test.

## Patches

1. **[`0001-riscv32-baremetal-targets.patch`](./0001-riscv32-baremetal-targets.patch)** (28 files, +230/-58 lines)
   - Adds `TargetArch.RiscV32` (`llvm_name() == "riscv32"`), `TargetOsKind.BareMetal`, `ParsedEnv.Elf`, `CAbi.RiscVIlp32`, and `TargetRuntime.EmbeddedFreestanding`.
   - Adds three canonical `TARGET_PROFILES` / `TARGET_SPECS` rows and `blood.drive_core.Target` constants:
     - `riscv32imc-unknown-none-elf` (`esp32c3` / `ESP32C3`)
     - `riscv32imac-unknown-none-elf` (`esp32c6` / `ESP32C6`)
     - `riscv32imafc-unknown-none-elf` (`esp32p4` / `ESP32P4`)
   - Sets exact LLVM data layout `e-m:e-p:32:32-i64:64-n32-S128`, `PtrWidth.B32`, ELF object format with COMDAT, omitted blame section (compact blame IDs), RISC-V ILP32 C aggregate ABI (`riscv_ilp32_agg`), and RV32 volatile access width gating (`U8`/`U16`/`U32` allowed, `U64` refused).
   - Registers `LlvmArch.RISCV` (`LLVMInitializeRISCV{TargetInfo,Target,TargetMC,AsmPrinter,AsmParser}`) in `compiler/emit/libllvm/load.blood`.
   - Updates exhaustive target tables and tests (`target_spec_tests.blood`, `target_profile_tests.blood`, `target_tests.blood`, `volatile_tests.blood`).

2. **[`0002-embedded-freestanding-rt-and-align.patch`](./0002-embedded-freestanding-rt-and-align.patch)** (7 files, +477/-13 lines)
   - Adds `loop_align_for(target, looped)` in `compiler/llvm/ir.blood`, emitting `align 2` on embedded freestanding RISC-V targets (preserving 16-bit RVC code density instead of `align 64` cache-line padding) while keeping `align 64` byte-for-byte on desktop/Wasm targets.
   - Extends Release-mode compact trap sites (`@__blood_trap_*_id`) to all freestanding targets (`compiler/llvm/body/wasm.blood`).
   - Adds `compiler/llvm/runtime/embedded.blood` (wired into `write_unit_runtime` in `compiler/llvm/llvm_unit_rt.blood`): emits a minimal ~124 B static-RAM bare-metal runtime with zero 202 KiB host slab cache, zero WASI/POSIX libc assumptions, zero `align 64`, and all traps forwarding `(kind: i32, fn_id: i32, expr_id: i32)` to external board hook `@__blood_embedded_trap`.
   - Adds `compiler/llvm/llvm_riscv32_tests.blood` covering target profiles, `CAbi.RiscVIlp32` aggregate classification, RV32 IR emission, embedded runtime invariants, and live `llc -mtriple=riscv32-unknown-none-elf -mattr=+m,+a,+c -O2 -filetype=obj` object compilation.

## How to Apply

```bash
git clone --depth 1 --branch dev https://github.com/anomalyco/blood.git blood-upstream
cd blood-upstream
git am /path/to/blood-esp/compiler/upstream_patches/0001-riscv32-baremetal-targets.patch
git am /path/to/blood-esp/compiler/upstream_patches/0002-embedded-freestanding-rt-and-align.patch
```

(Alternatively, `git apply` both patches in order.)

## Verification Results

Run inside the patched `anomalyco/blood` checkout with `export PATH="$HOME/.blood/bin:$PATH"`:

```text
$ blood test compiler/codegen/target_spec_tests.blood
ok listed=0 picked=3 executed=2 passed=3 failed=0 skipped=0 refused=0 cached=1

$ blood test compiler/llvm/target_profile_tests.blood
ok listed=0 picked=7 executed=4 passed=7 failed=0 skipped=0 refused=0 cached=3

$ blood test compiler/drive_core/target_tests.blood
ok listed=0 picked=14 executed=13 passed=14 failed=0 skipped=0 refused=0 cached=1

$ blood test compiler/llvm/volatile_tests.blood
ok listed=0 picked=8 executed=7 passed=8 failed=0 skipped=0 refused=0 cached=1

$ blood test compiler/llvm/llvm_riscv32_tests.blood
ok listed=0 picked=4 executed=3 passed=4 failed=0 skipped=0 refused=0 cached=1

$ blood check compiler/emit/libllvm/load.blood && blood check compiler/llvm/runtime/embedded.blood
ok: check
ok: check
```

Notes on `compiler/llvm/llvm_wasm32_tests.blood`: 14/19 tests pass; the 5 failures are exclusively host environment checks (`assert wasm_ld != ""` at lines 917, 1030, 1418, 2035, 2195) because `wasm-ld` is not installed on this test host.

## Companion RFCs

- [`docs/upstream-rfcs/001-riscv32-target-profile.md`](../../docs/upstream-rfcs/001-riscv32-target-profile.md)
- [`docs/upstream-rfcs/002-embedded-freestanding-rt.md`](../../docs/upstream-rfcs/002-embedded-freestanding-rt.md)
- [`docs/upstream-rfcs/003-volatile-mmio-and-sections.md`](../../docs/upstream-rfcs/003-volatile-mmio-and-sections.md)
- [`docs/upstream-rfcs/004-compact-32bit-and-iram-tiering.md`](../../docs/upstream-rfcs/004-compact-32bit-and-iram-tiering.md)
