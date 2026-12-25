# RFC 001: Bare-Metal RISC-V32 Target Profiles (`esp32c3`, `esp32c6`, `esp32p4`)

- **Status:** Implemented & verified in [`0001-riscv32-baremetal-targets.patch`](../../compiler/upstream_patches/0001-riscv32-baremetal-targets.patch)
- **Upstream base commit:** `anomalyco/blood@856bb9c191729a25328182660baef236cba8e7e4` (`dev`)
- **Target hardware:** Espressif ESP32-C3 (`rv32imc`), ESP32-C6 (`rv32imac`), ESP32-P4 (`rv32imafc`)

---

## 1. Motivation

Upstream Blood currently models 18 machine profiles (`TARGET_PROFILES` in `compiler/codegen/target_profile.blood:361-380`) across three architectures (`TargetArch.Aarch64`, `TargetArch.X86_64`, `TargetArch.Wasm32`) and 20 closed `(LlvmTarget, ParsedEnv)` pairs (`TARGET_SPECS` in `compiler/codegen/target_contract.blood:154-175`).

Blood already has a complete 32-bit pointer spine (`PtrWidth.B32` in `compiler/codegen/layout.blood:18-22`, 32-bit C-ABI narrowing in `compiler/llvm/ir/preamble.blood:300-405`, and 32-bit zero-padding `str` handles `{ ptr, i32, i64, i64 }` in `compiler/llvm/abi.blood:218-223`), built originally for `Wasm32Unknown` and `Wasm32Wasi`. However, compiling Blood for bare-metal 32-bit RISC-V microcontrollers (ESP32-C3/C6/P4) is blocked by:

1. No `TargetArch.RiscV32` variant or `LlvmTarget` rows for `riscv32im[a][f]c-unknown-none-elf`.
2. No `TargetOsKind.BareMetal` (`none`) or `ParsedEnv.Elf` (`elf`) environment distinct from WebAssembly's `TargetOsKind.Unknown` / `ParsedEnv.Wasm`.
3. No `CAbi.RiscVIlp32` calling convention in `compiler/codegen/abi.blood:7` and `compiler/llvm/ffi/caggregate.blood:57`.
4. No `TargetRuntime.EmbeddedFreestanding` contract in `compiler/codegen/target_contract.blood:71`.
5. No `LlvmArch.RISCV` target initialization in `compiler/emit/libllvm/load.blood:37-65`.
6. Exhaustive `TargetArch` / `LlvmTarget` matches across codegen, LLVM emission, and driver modules (notably `volatile_width_ok` in `compiler/llvm/llvm_rt_glue.blood:571`, which must explicitly reject 64-bit single-instruction volatile accesses on RV32).

---

## 2. Target Specification

### 2.1 New `LlvmTarget` Rows and Aliases

| `LlvmTarget` | CLI Alias (`spelling`) | Canonical LLVM Triple | MCU Family | ISA Extensions |
|---|---|---|---|---|
| `LlvmTarget.RiscV32Imc` | `esp32c3` | `riscv32imc-unknown-none-elf` | ESP32-C3 | RV32IMC |
| `LlvmTarget.RiscV32Imac` | `esp32c6` | `riscv32imac-unknown-none-elf` | ESP32-C6 | RV32IMAC |
| `LlvmTarget.RiscV32Imafc` | `esp32p4` | `riscv32imafc-unknown-none-elf` | ESP32-P4 | RV32IMAFC |

The triple parser (`parse_triple_checked` in `compiler/codegen/target_profile.blood:811-940`) accepts:
- Exact aliases (`esp32c3`, `esp32c6`, `esp32p4`)
- Canonical 4-part triples (`riscv32imc-unknown-none-elf`, `riscv32imac-unknown-none-elf`, `riscv32imafc-unknown-none-elf`)
- Vendor-omitted 3-part triples (`riscv32imc-none-elf`, `riscv32imac-none-elf`, `riscv32imafc-none-elf`)
- Generic bare-metal RV32 (`riscv32-unknown-none-elf`, `riscv32-none-elf` -> `LlvmTarget.RiscV32Imac`)
- Rejects unsupported pairings (`riscv32-unknown-linux-gnu`, `riscv32-apple-darwin`, `riscv32-pc-windows-msvc`, `x86_64-unknown-none-elf`, `wasm32-unknown-none-elf`).

### 2.2 `TargetProfile` & `TargetSpec` Fields

All three rows share `riscv32_baremetal_profile` (`compiler/codegen/target_profile.blood`):

| Field | Value | Rationale |
|---|---|---|
| `arch` | `TargetArch.RiscV32` | `TargetArch.llvm_name()` -> `"riscv32"` |
| `os` | `TargetOsKind.BareMetal` | Avoids collision with `Option.None` shorthand `.None` |
| `ptr_width` | `PtrWidth.B32` | 32-bit pointers (`ptr_bytes == 4`) |
| `c_abi` | `CAbi.RiscVIlp32` | RISC-V ILP32 psABI (`XLEN = 32`) |
| `c_narrow_int_ext` | `CNarrowIntExt.SignZeroExt` | RV32 psABI sign/zero-extends `i8`/`i16` to XLEN |
| `c_bool_ext` | `CBoolExt.ZeroExt` | RV32 psABI zero-extends `_Bool` (`i1`) to XLEN |
| `obj_format` | `ObjFormat.Elf` | Standard 32-bit ELF (`elf32-littleriscv`) |
| `weak_strategy` | `WeakStrategy.ElfComdat` | Enables `$sym = comdat any` & `--gc-sections` |
| `blame_section` | `BlameSection.Omitted` | Emits compact 8-byte `{ magic, fn_id }` records (`llvm_unit_rt.blood:814`) |
| `endian` | `Endian.Little` | Little-endian RISC-V |
| `os_tag()` | `3u8` | Shares 32-bit freestanding tag (`compiler/eval/interp_test.blood:65-67`) |
| `is_freestanding()` | `true` | Routes through freestanding runtime & compact trap pipeline |
| `is_embedded_freestanding()` | `true` | Distinguishes bare-metal MCU from Wasm32 freestanding |
| `TargetSpec.runtime` | `TargetRuntime.EmbeddedFreestanding` | `StderrSink.Noop`, `ErrnoProvider.FreestandingStub`, `ParsedEnv.Elf` |
| `TargetSpec.fp16` | `Fp16Mode.FreestandingI32` | Uses 32-bit `i32`-carried software IEEE-754 binary16 helpers |

### 2.3 Exact LLVM Data Layout

In `shard_layout` (`compiler/llvm/ir.blood:900-914`):

```llvm
target datalayout = "e-m:e-p:32:32-i64:64-n32-S128"
```

Verified directly against `clang 23.1.8 --target=riscv32-unknown-none-elf -march=rv32imac -mabi=ilp32 -S -emit-llvm`:
- `e` — little-endian
- `m:e` — ELF mangling
- `p:32:32` — 32-bit pointers, 32-bit aligned
- `i64:64` — 64-bit integers aligned to 64 bits
- `n32` — native integer register width = 32 bits (`XLEN = 32`)
- `S128` — 128-bit stack natural alignment (RISC-V psABI standard stack alignment)

---

## 3. Calling Convention: `CAbi.RiscVIlp32`

In `compiler/codegen/abi.blood:7-32`, `CAbi.RiscVIlp32` maps to `c_abi_ptr -> PtrWidth.B32`.
In `compiler/llvm/ffi/caggregate.blood`, `riscv_ilp32_agg(l: TypeLayout)` lowers C aggregate parameters and return values per the RISC-V ILP32 psABI (`XLEN = 32`, verified against Clang 23):

| Record Size (`l.size`) | Alignment (`l.align`) | `CAgg.pass` | LLVM IR Type | Registers |
|---|---|---|---|---|
| `0` | any | `CPass.ZeroSized` | `void` | none |
| `1..=4` (`<= XLEN`) | any | `CPass.Scalar` | `i8` / `i16` / `i24` / `i32` | 1 GPR (`a0`) |
| `5..=7` | any | `CPass.Scalar` | `i40` / `i48` / `i56` | 2 GPRs (`a0`, `a1`) |
| `8` (`2 * XLEN`) | `>= 8` | `CPass.Scalar` | `i64` | 2 GPRs (`a0`, `a1`) |
| `8` (`2 * XLEN`) | `< 8` | `CPass.Scalar` | `[2 x i32]` | 2 GPRs (`a0`, `a1`) |
| `> 8` (`> 2 * XLEN`) | any | `CPass.Memory` | `ptr noalias nonnull align N` + `sret` | pointer in GPR |

Using `CPass.Scalar` (which stages exact `a.size` bytes in `caggregate.blood:415-470` and `trampoline_emit.blood:716`) avoids the 64-bit assumptions of `CPass.Word` (8 B) and `CPass.Pair` (16 B) and emits zero uninitialized padding reads.

*(Future extension for `RiscV32Imafc` / `ilp32f` hardware floating-point ABI: single-precision float structs `{ float }` and `{ float, float }` can be classified into `fa0`/`fa1` once `-mabi=ilp32f` is selected; `ilp32` soft-float ABI stays binary-compatible with integer-only bootloaders and ROM stubs.)*

---

## 4. In-Process `libLLVM` Target Registration

In `compiler/emit/libllvm/load.blood:37-65`:
- Add `LlvmArch.RISCV` with `libllvm_arch_name -> "RISCV"` and `libllvm_arch_bit -> 8u32` (bit 3 in `RtRoot[ROOT_LIBLLVM_TARGETS]`).
- Match `head.starts_with("riscv32") || head.starts_with("riscv64")` in `libllvm_arch_for`.
- `libllvm_ensure_target` (`load.blood:318-353`) then dynamically binds and invokes all five LLVM C API initializers under `LIBLLVM_ARCH_LOCK` before `PoolTasks` fan-out:
  - `LLVMInitializeRISCVTargetInfo`
  - `LLVMInitializeRISCVTarget`
  - `LLVMInitializeRISCVTargetMC`
  - `LLVMInitializeRISCVAsmPrinter`
  - `LLVMInitializeRISCVAsmParser`

---

## 5. Architecture-Specific Invariants Updated

| File | Location | Decision for `TargetArch.RiscV32` |
|---|---|---|
| `compiler/llvm/llvm_rt_glue.blood` | `volatile_width_ok` (L571) | `.U8 \| .U16 \| .U32 => true`; **`.U64 => false`** (RV32 has no 64-bit load/store; fails closed with `BodyGap` rather than silently splitting into two 32-bit MMIO transactions) |
| `compiler/llvm/llvm_crash_unwind.blood` | `crash_target_layout` (L100) | `ret_sub: 2` (RVC 16-bit compressed instruction minimum length); `posix_crash_target_layout -> .None` |
| `compiler/llvm/llvm_body.blood` | `emit_frame_address` (L13), `BlackBox` spin hint (L250) | Returns `0` for `frame_address`; no-op spin hint (matches `Wasm32`) |
| `compiler/llvm/runtime/sigs.blood` | `rt_tls_model` (L867) | Plain `"thread_local"` (avoids `initialexec` GOT TLS relocations on bare-metal ELF) |
| `compiler/llvm/crypto/sha256.blood` | `sha256_plan` (L170), `clmul_u64_mode` (L309) | Software scalar SHA-256 and branchless software CLMUL |
| `compiler/llvm/loop_idioms.blood` | `target_is_little_endian` (L203) | `true` |
| `compiler/llvm/ir/unit_consts.blood` | `render_typed_int_array_const` (L136) | Accepted (little-endian) |
| `compiler/drive_core/target.blood` | L57-61, L166-176 | Exports `ESP32C3`, `ESP32C6`, `ESP32P4`, `Target.is_embedded`, `Target.is_riscv32` |

---

## 6. Verification

All compiler test suites pass with Patch 1 applied (`blood test` on `compiler/codegen/target_spec_tests.blood`, `compiler/llvm/target_profile_tests.blood`, `compiler/drive_core/target_tests.blood`, `compiler/llvm/volatile_tests.blood`, plus `blood check compiler/emit/libllvm/load.blood`).
