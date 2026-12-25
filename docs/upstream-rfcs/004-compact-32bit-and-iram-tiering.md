# RFC 004: Compact 12-Byte 32-Bit Handles & Automatic Hot-IRAM / Cold-Flash Tiering

- **Status:** Design RFC (code-grounded against `anomalyco/blood@856bb9c191729a25328182660baef236cba8e7e4`)
- **Depends on:** [RFC 001](001-riscv32-target-profile.md), [RFC 002](002-embedded-freestanding-rt.md), [RFC 003](003-volatile-mmio-and-sections.md)

---

## 1. Motivation

Two microarchitectural realities dominate ESP32 firmware performance and SRAM/IRAM capacity:

1. **Handle size inflation on 32-bit targets:** Even with `PtrWidth.B32` (`compiler/codegen/layout.blood:18-22`), Blood currently lays out `Slice`, `Buf`, and `Str` with **64-bit `len` and `cap` words** (`compiler/codegen/layout.blood:555-557` and `compiler/llvm/abi.blood:211-231, 323-325`):
   - `[T]` / `view str`: **16 bytes, `align 8`** (`{ ptr, i64 }` = 4 B ptr + **4 B wasted pad** + 8 B len)
   - `buf<T>`: **24 bytes, `align 8`** (`{ ptr, i64, i64 }` = 4 B ptr + **4 B wasted pad** + 8 B len + 8 B cap)
   - `str`: **24 bytes, `align 8`** (`{ ptr, i32, i64, i64 }`), AND because `cap_niche` is disabled on `PtrWidth.B32`, `Option<str>` balloons to **32 bytes** (`compiler/llvm/llvm_wasm32_tests.blood:135`).
   - On RV32 (`XLEN = 32`), every `len`/`cap` arithmetic op on `i64` emits **two-register 64-bit carry chains** (`add` + `sltu` + `add`) and doubles register pressure across `a0..a7`!

2. **Split IRAM vs. QSPI Flash memory hierarchy:** On ESP32-C3/C6/P4, code in **IRAM** (`.iram1.text`, single-cycle zero-wait-state execution, ~32–128 KiB available) runs 3–10x faster than code in **QSPI Flash** (`.flash.text`, cache-miss penalty of 40–100+ cycles), while flash holds megabytes of cold code. Blood **already has** a sophisticated hot/cold `libLLVM` shard partitioning and optimization pipeline (`compiler/emit/libllvm.blood`, `compiler/emit/cc/ir.blood`, `compiler/emit/shard/plan.blood`) that maps almost 1:1 onto Hot-IRAM (`-O3`) vs. Cold-Flash (`-Oz`).

---

## 2. Part A: Compact 32-Bit Handles (`HandleWidth.Compact32`)

### 2.1 Layout Comparison

Introduce `HandleWidth` (`Wide64` for 64-bit & Wasm32 backwards compatibility, `Compact32` for `TargetRuntime.EmbeddedFreestanding`):

| Type | Current B32 (`Wide64`) | Proposed `Compact32` | Savings |
|---|---|---|---|
| `[T]` / `view str` | `{ ptr, i64 }` — **16 B, align 8** (4 B pad) | `{ ptr, i32 }` — **8 B, align 4** (0 B pad) | **-50% size**, fits in 2 RV32 GPRs (`a0, a1`) |
| `buf<T>` | `{ ptr, i64, i64 }` — **24 B, align 8** (4 B pad) | `{ ptr, i32, i32 }` — **12 B, align 4** (0 B pad) | **-50% size**, fits in 3 RV32 GPRs (`a0..a2`) |
| `str` | `{ ptr, i32, i64, i64 }` — **24 B, align 8** (23 B SSO) | `{ ptr, i32, i32 }` — **12 B, align 4** (11 B SSO) | **-50% size**, zero padding |
| `Option<str>` / `Option<buf<T>>` | **32 B, align 8** (niche disabled on B32) | **12 B, align 4** (32-bit `cap` niche!) | **-62.5% size** |
| `std.bytes.Bytes` | **32 B** (`BYTES_LEN_OFFSET = 24`) | **16 B** (`BYTES_LEN_OFFSET = 12`) | **-50% size** |

### 2.2 Exact Compiler Constants & Codegen Seams

All handle layout facts live in two files, making `HandleWidth` parameterization clean and localized:

1. **`compiler/codegen/layout.blood`:**
   - Add `pub enum HandleWidth { Wide64, Compact32 }` (projected from `TargetProfile` / `AbiMemo`).
   - Replace hardcoded `layout(16, 8)` / `layout(24, 8)` at `layout.blood:555-557`:
     - `BirTypeNode.Slice` -> `Wide64: layout(16, 8)`, `Compact32: layout(8, 4)`
     - `BirTypeNode.Buf` / `BirTypeNode.Str` -> `Wide64: layout(24, 8)`, `Compact32: layout(12, 4)`
     - `BirTypeNode.View` / `Mut` when `view_is_pair(m, elem)` -> `Wide64: layout(16, 8)`, `Compact32: layout(8, 4)`
   - Re-enable `dense_layout_now` (`layout.blood:621`) for `Compact32` slices/bufs (zero padding bytes!).
   - Parameterize niche & SSO constants (`layout.blood:78-99`):
     - `CAP_LIMIT_32: u32 = 0x4000_0000` (`1 << 30`, 1 GiB — exceeds every MCU address space while reserving the top two bits!)
     - `STR_NICHE_FIRST_32: u32 = 0xC000_0000` (bits 31..30 = `11` -> `Option<str>.None` fits inside the 12-byte cell!)
     - `SSO_MAX_LEN_32: u64 = 11` (byte 11 holds `0x80 | len`, low 4 bits `0..=11`, bits 7..6 = `10`, disjoint from `00` heap cap `< 1 << 30` and `11` niche!).
     - `BYTES_LEN_OFFSET` becomes `handle_bytes(memo.handle)` (`24` vs `12`).
2. **`compiler/llvm/abi.blood`:**
   - Parameterize `handle_ty_for(h: HandleWidth)` (`"{ ptr, i64, i64 }"` vs `"{ ptr, i32, i32 }"`) and `slice_ty_for(h: HandleWidth)` (`"{ ptr, i64 }"` vs `"{ ptr, i32 }"`), replacing hardcoded `"{ ptr, i64 }"` at `abi.blood:323` and `handle_ty()` at `abi.blood:211, 325`.
   - Update `str_handle_ty`: for `Compact32`, `"{ ptr, i32, i32 }"` has **zero padding**, so `str_len_idx = 1` and `str_cap_idx = 2` (eliminating the Wasm32 4-field `{ ptr, i32, i64, i64 }` workaround!).
   - In `BirOp.SliceLen`, `BufLen`, `BufGet`, `StrLen`, `StrByte`, `CheckBounds`: emit native 32-bit `i32` bounds comparisons and `getelementptr inbounds T, ptr %p, i32 %idx` (zero-extending to `i64` only when a Blood `u64` result register is demanded), cutting RV32 loop indexing code size by ~40%.

---

## 3. Part B: Automatic Hot-IRAM (`.iram1.text` `-O3`) / Cold-Flash (`.flash.text` `-Oz`) Tiering

### 3.1 Building on Blood's Existing Hot/Cold `libLLVM` Infrastructure

Blood already implements multi-tier in-process `libLLVM` compilation and cold-function partitioning:

| Existing Upstream Mechanism | Location | Current Behavior |
|---|---|---|
| `LIBLLVM_TIERS: [LibllvmTierSpec; 7]` | `compiler/emit/libllvm.blood:264-280` | Level 3 = `-O3` (`default<O3>`, unroll=1); Level 4 (`LIBLLVM_LEVEL_COLD`) = `-Ocold` (`CodeGenLevelNone`); Level 5 = `-Os`; Level 6 (`LIBLLVM_LEVEL_OZ`) = `-Oz` (`default<Oz>`). |
| `emit_unit_opt_level(u, cc)` | `compiler/emit/cc/ir.blood:44-53` | Routes `shard_*` with `emit_ir_all_cold(u.ir)` to `LIBLLVM_LEVEL_COLD`, `glue_shard_*` to `-O1`, `entry` to `LIBLLVM_LEVEL_COLD`, and hot shards to `o.level` (`-O3`). |
| `emit_fn_cold_units` / `emit_fn_cold_bucket_count` | `compiler/emit/shard/plan.blood:177-284`, `plan/buckets.blood:572-598` | Partitions functions into separate **hot shards** (`0..k_hot`) and **cold shards** (`k_hot..k`, reserving `k / 4` buckets) based on `COLD_PREFIXES` and `@cold`. |
| `FnPlacement` (`Normal` / `Cold`) | `compiler/llvm/ir.blood:65-90` | Renders `cold minsize` on cold functions in `push_ir_fn_def`. |

### 3.2 Embedded IRAM / Flash Extension

For `TargetRuntime.EmbeddedFreestanding`, extend these four existing touchpoints — **no new optimization infrastructure is needed**:

1. **Classification (`FnPlacement` in `compiler/llvm/ir.blood:65` & `compiler/emit/shard/plan.blood:177`):**
   - Add `FnPlacement.HotIram` and `FnPlacement.ColdFlash` (or project section names from `FnPlacement` when `target_is_embedded_freestanding(target)`):
     - **Hot-IRAM (`.iram1.text`):**
       - Any function annotated `@interrupt` (mandatory on ESP32: flash cache is disabled during SPI flash erase/write, so ISRs MUST live in IRAM!).
       - Any function explicitly annotated `@section(".iram1.text")` or `@hot` (proposed sibling to `@cold`).
       - Small looped functions (`IrFnDef.looped && !d.cold && inst_count <= IRAM_AUTO_MAX_INSTS`) up to a configurable IRAM budget (`--iram-budget-bytes`, default `16384` B on ESP32-C3/C6).
     - **Cold-Flash (`.flash.text`):**
       - Every `@cold` function, error/trap path (`@__blood_trap_*`), `glue_shard_*`, initialization/CLI/logging code, and every function outside the IRAM budget.
2. **Section Emission (`push_ir_fn_def_with_align` in `compiler/llvm/ir.blood:80-95`):**
   - When `target_is_embedded_freestanding(target)` and no explicit `@section` overrides it:
     - `FnPlacement.HotIram` emits `section ".iram1.text.<sym>" align 4 ` (4-byte aligned in IRAM for optimal branch-target fetch; no `minsize`).
     - `FnPlacement.ColdFlash` emits `section ".flash.text.<sym>" minsize align 2 ` (RVC 16-bit density in QSPI flash; per-function subsection preserves `--gc-sections`).
3. **Per-Shard `libLLVM` Optimization Tier (`emit_unit_opt_level` in `compiler/emit/cc/ir.blood:44-53`):**
   - On `TargetRuntime.EmbeddedFreestanding` when building in Release mode:
     - Hot-IRAM shards (`0..k_hot`): compile at **`Level 3` (`-O3`, `default<O3>`, loop unrolling enabled)** for peak DSP/ISR/control-loop throughput.
     - Cold-Flash shards (`k_hot..k`), `glue_shard_*`, and `rt.ll`: compile at **`LIBLLVM_LEVEL_OZ` (Level 6, `-Oz`, `default<Oz>`, `unroll = 0`)** — note that `libllvm_pass_pipeline_for` (`compiler/emit/libllvm.blood:320-322`) currently maps `-Os`/`-Oz` to `default<O2>` on LLVM >= 23 as a host workaround; for embedded RISC-V32 targets, pass `default<Oz>` directly (or tag every cold function `optsize minsize`) so LLVM's RV32 backend emits aggressive RVC `c.*` instructions and millicode save/restore outlines (`-msave-restore`).
4. **Linker Script Integration:**
   - Because each function lands in `.iram1.text.<sym>` or `.flash.text.<sym>`, standard ESP-IDF linker scripts (`*(.iram1 .iram1.*)` and `*(.flash.text .flash.text.*)`) place Blood functions into the exact hardware memory regions automatically — with zero manual linker-script edits required by firmware authors!

---

## 4. Expected Impact on ESP32-C6 (512 KiB SRAM, 4 MiB Flash)

| Metric | Baseline (Wide64 + Uniform `-O3` + `align 64`) | With RFC 002 + RFC 004 |
|---|---|---|
| Runtime static RAM | > 202 KiB (host cache) | **~124 B** (Patch 2) |
| `Vec<T>` / `str` / `Option<str>` handle size | 24 B / 24 B / 32 B | **12 B / 12 B / 12 B** |
| Looped function entry padding | up to 62 B (`align 64`) | **0–2 B (`align 2` Flash / `align 4` IRAM)** |
| Cold code size (flash) | `-O3` unrolled | **`-Oz` + RVC (`-25%` to `-40%` flash bytes)** |
| ISR & hot loop latency | Flash XIP cache-miss risk | **Guaranteed IRAM `-O3` single-cycle fetch** |
