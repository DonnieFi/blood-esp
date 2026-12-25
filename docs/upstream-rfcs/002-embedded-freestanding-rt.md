# RFC 002: Minimal Embedded Freestanding Runtime & Compact Function Alignment

- **Status:** Implemented & verified in [`0002-embedded-freestanding-rt-and-align.patch`](../../compiler/upstream_patches/0002-embedded-freestanding-rt-and-align.patch)
- **Upstream base commit:** `anomalyco/blood@856bb9c191729a25328182660baef236cba8e7e4` (`dev`)
- **Depends on:** [RFC 001](001-riscv32-target-profile.md)

---

## 1. Problem Statement

On desktop/server targets, Blood's runtime and LLVM code generator make three assumptions that are fatal on ESP32-class microcontrollers (400–512 KiB SRAM, 4–16 MiB QSPI flash):

### 1.1 Host Runtime RAM Overhead (> 202 KiB per thread)
Auditing `std/rt/` and `compiler/llvm/runtime/` in commit `856bb9c1` reveals the exact memory budget of the host runtime:

| Component | Upstream Location | Size |
|---|---|---|
| Per-thread buffer cache (`BUF_CACHE_CLASSES = 15`, depths `256..4`) | `std/rt/mem.blood:35-55`, verified in `std/rt/buf_tests.blood:530-537` | **206,944 B (~202 KiB) / thread** |
| Small-block slab L2 radix bitmap (`SLAB_L2_BYTES`) | `std/rt/slab.blood:50` | **524,288 B (512 KiB) / L2 table** |
| Slab chunk & default retain floor (`SLAB_CHUNK_BYTES`, `SLAB_KEEP`) | `std/rt/slab.blood:25-75` | **1 MiB chunk / 4 MiB floor** |
| Arena slab (`ARENA_SLAB_BYTES`) | `std/rt/arena.blood:30-33` | **1 MiB / slab (4 MiB spare cap)** |
| Process root (`RtRoot`: `[u64; 128]`, `@align(64)`) + TLS (`RtTls`: `[u64; 64]`) | `std/rt/mem.blood:119-122, 316-319` | **1,536 B** |
| Wasm32 freestanding allocator bins + inline drop stack (`CELL_DROP_INLINE_CAP = 64`) | `compiler/llvm/runtime/freestanding.blood:221, 706` | **~2.3 KiB + Wasm linear-memory intrinsics** |
| Host export trap buffer (`EXPORT_ERR_BYTES = 1024`) + `FAIL_TRACE_TYPE` | `compiler/llvm/runtime/sigs.blood:659, 667` | **~1.3 KiB / thread** |

On ESP32-C3 (400 KiB total SRAM) or ESP32-C6 (512 KiB total SRAM shared with Wi-Fi/BLE stacks and FreeRTOS tasks), a 202 KiB per-thread buffer cache alone consumes **40–50% of all chip RAM** before `main()` runs.

### 1.2 `align 64` Function Padding Bloat
In `compiler/llvm/ir.blood`, every looped function emits `align 64` (`sh_addralign = 64`):
- `push_ir_fn_def` (`compiler/llvm/ir.blood:85`): `if d.looped && !d.cold { out.push("align 64 ") }`
- `ir_glue_render` (`compiler/llvm/ir.blood:173`): `if d.linkage is IrGlueLinkage.WeakOdr && d.looped { emit("align 64 ") }`
- `loop_align` (`compiler/llvm/ir.blood:289`): `if looped { "align 64 " } else { "" }` (used in `unit/export.blood:1257`, `ffi/trampoline_emit.blood:378`, `objc/block.blood:555`)
- `@__blood_buf_empty` (`compiler/llvm/llvm_rt_prelude.blood:69`, `freestanding.blood:173`): `align 64`

On x86-64/ARM64, 64-byte alignment prevents hot loops from straddling L1i cache lines. On RV32IMC/IMAC/IMAFC (16-bit RVC compressed instructions, no 64-byte I-cache line fetch penalty on small MCU instruction buffers), `align 64` inserts up to **62 bytes of dead `c.nop` padding before every single looped function** — costing 15–30% of IRAM/flash footprint across a typical firmware image.

### 1.3 Host/Wasm Runtime Assumptions in `unit_rt_ir`
`write_unit_runtime` (`compiler/llvm/llvm_unit_rt.blood:354-365`) previously only handled `LlvmTarget.Wasm32Unknown` as freestanding (calling `rt.emit_wasm_rt_ir()` which depends on `@llvm.wasm.memory.{size,grow}.i32` and `@__heap_base`) and otherwise assumed POSIX (`sigaction`, `dprintf`, `mmap`, `environ`) or WASI (`wasi_snapshot_preview1`).

---

## 2. Design

### 2.1 Target-Aware Loop Alignment (`loop_align_for`)
Introduce `loop_align_for(target: LlvmTarget, looped: bool) -> str` in `compiler/llvm/ir.blood`:

```blood
pub fn loop_align_for(target: LlvmTarget, looped: bool) -> str {
    if !looped { return "" }
    if target_is_embedded_freestanding(target) { "align 2 " } else { "align 64 " }
}
```

- `shard_finish` (`compiler/llvm/ir.blood:948-952`) passes `target` to `push_ir_fn_def_for` and `push_ir_glue_def_for`.
- Export wrappers (`compiler/llvm/unit/export.blood:1257`) and callback trampolines (`compiler/llvm/ffi/trampoline_emit.blood:378`) switch from `loop_align(t.looped)` to `loop_align_for(target, t.looped)`.
- All 18 existing desktop/mobile/Wasm targets remain **byte-for-byte identical** (`align 64`).
- Embedded RISC-V32 targets emit `align 2` on looped functions (matching RVC 16-bit instruction alignment; zero `align 64` in emitted IR).

### 2.2 Compact Trap Sites in Embedded Freestanding Mode
Extend `wasm_compact_traps_on` (`compiler/llvm/body/wasm.blood:6-8`) from `target is LlvmTarget.Wasm32Unknown` to `target_is_freestanding(target)`:
- In Release mode (`LocateMode.Off`), every `@.site_*` global is eliminated and rewritten to immediate `call void @__blood_trap_<kind>_id(i32 fn_id, i32 expr_id)` — keeping **zero ASCII function names or format strings in flash**.
- In Debug mode (`LocateMode.On`), `push_blame_cstr_linkage` (`compiler/llvm/llvm_unit_rt.blood:814`) emits the 8-byte compact `{ i32 0x00324201, i32 fn_id }` record (`align 4`) instead of a full symbol string.

### 2.3 Minimal Embedded Freestanding Runtime (`compiler/llvm/runtime/embedded.blood`)
Wire `write_unit_runtime` (`compiler/llvm/llvm_unit_rt.blood:354-365`) to dispatch `LlvmTarget.RiscV32Imc | RiscV32Imac | RiscV32Imafc` to `rt.emit_embedded_rt_ir(target)`:

#### Static RAM Footprint (< 1 KiB — ~144 Bytes Total)

| Global(s) | Type & Alignment | Bytes |
|---|---|---|
| `@__blood_last_trap` | `{ i32, i32, ptr, i32 }`, `align 4` | 16 B |
| `@__blood_buf_empty` | `[8 x i8]`, `align 4` | 8 B |
| `@__blood_embedded_errno` | `i32`, `align 4` | 4 B |
| 64-bit counters (`heap_allocs`, `heap_bytes`, `heap_deadline`, `arena_wm`, `arena_cap`, `buffer_copies`, `copy_deadline`, `steps_left`) | `8 × i64`, `align 8` | 64 B |
| 32-bit pointers & scalars (`arena_base`, `arena_drops`, `argc`, `argv`, `environ`, `active_scope`, `test_skip_hook`, `trap_code`) | `8 × (ptr\|i32)`, `align 4` | 32 B |
| **Total static runtime state** | | **124 B** (< 1 KiB) |

Zero 202 KiB host slab cache (`@__blood_buf_cache`), zero 512 KiB L2 bitmaps, zero 2 KiB inline drop stack, zero 1 KiB export error string buffer, zero Wasm linear-memory bin tables.

#### External Board / BSP Contract

The emitted `rt.ll` declares only five external board-provided C-ABI symbols:

```llvm
declare void @__blood_embedded_trap(i32 %kind, i32 %fn_id, i32 %expr_id) cold noreturn noinline nounwind
declare noalias ptr @malloc(i32) nounwind
declare void @free(ptr) nounwind
declare noalias ptr @calloc(i32, i32) nounwind
declare ptr @realloc(ptr, i32) nounwind
```

- **Trap contract:** Every trap handler (`@__blood_trap_<name>`, `@__blood_trap_<name>_id`, `@__blood_trap_bounds`, `@__blood_trap_overflow_among`, `@__blood_rt_trap`, `@__blood_fail_report`, `@_exit`) records `(kind, expr_id, fn_id, 0)` into `@__blood_last_trap` via volatile stores and tail-calls `@__blood_embedded_trap(i32 %kind, i32 %fn_id, i32 %expr_id)`. A board HAL (or ESP-IDF glue) implements `void __blood_embedded_trap(int32_t kind, int32_t fn_id, int32_t expr_id)` to log via UART/JTAG, halt in `ebreak`, or trigger a watchdog reset.
- **Allocator contract:** `malloc`/`free`/`calloc`/`realloc` link directly to ESP-IDF's `heap_caps_malloc` / newlib heap or a static bump allocator, and are completely stripped by `--gc-sections` for allocation-free firmware (`@budget(max_heap_allocs: 0)`).
- **No POSIX / WASI symbols:** Zero references to `@sigaction`, `@dprintf`, `@printf`, `@fflush`, `@pthread_*`, `wasi_snapshot_preview1`, or `@llvm.wasm.*`.

---

## 3. Follow-Up Work (Stdlib Gating)

Once `std/rt/` honors `@target(os = ...)` or a freestanding feature gate (`std/rt/mem.blood` and `std/rt/slab.blood`):
- Bypass `buf_cache_depth` / `%BufCacheExt` (`std/rt/mem.blood:35-61`) and `std/rt/slab.blood` on `TargetRuntime.EmbeddedFreestanding`, forwarding `buf_alloc`/`buf_free` directly to `@malloc`/`@free` without allocating the 202 KiB per-thread cache.
- Optionally omit `thread_local` on single-core bare-metal targets (ESP32-C3/C6) so linker scripts do not need `.tdata`/`.tbss` initialization when no RTOS TLS pointer (`tp`) is configured.

---

## 4. Verification

Verified in `compiler/llvm/llvm_riscv32_tests.blood` (`blood test`):
- Emitted `riscv32imac-unknown-none-elf` shard IR contains `align 2 #0`, zero `align 64`, and compact `@__blood_trap_integer_overflow_id(...)`.
- Emitted `x86_64-unknown-linux-gnu` shard IR retains `align 64 #0`.
- Emitted `unit_rt_ir` for `esp32c3`, `esp32c6`, and `esp32p4` declares and calls `@__blood_embedded_trap(i32, i32, i32)`, emits `@__blood_buf_empty ... align 4`, and contains zero host slab / WASI / POSIX symbols.
- Both the emitted function shard and embedded `rt.ll` compile cleanly via live `llc -mtriple=riscv32-unknown-none-elf -mattr=+m,+a,+c -O2 -filetype=obj` into valid 32-bit RISC-V ELF object files.
