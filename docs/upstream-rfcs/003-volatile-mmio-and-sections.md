# RFC 003: Volatile MMIO, Linker Sections, Interrupt Attributes & RISC-V CSR Intrinsics

- **Status:** Design RFC (code-grounded against `anomalyco/blood@856bb9c191729a25328182660baef236cba8e7e4`)
- **Depends on:** [RFC 001](001-riscv32-target-profile.md), [RFC 002](002-embedded-freestanding-rt.md)

---

## 1. Current Upstream State

A thorough inspection of `anomalyco/blood@856bb9c1` shows that **half of the MMIO pipeline already exists in the compiler**, while the user-facing stdlib API, linker section attributes, ISR calling conventions, and RISC-V CSR/device-fence intrinsics remain unimplemented:

### What Already Exists
1. **Volatile BIR & LLVM ops:**
   - Intrinsics `IntrinsicId.VolatileLoadAt` (`compiler/ir/intrinsics.blood:258, 495, 814`) and `IntrinsicId.VolatileStoreAt` (`compiler/ir/intrinsics.blood:260, 496, 820`), both gated on `blood.Cap.Unsafe.bit()` and restricted to concrete `u8`/`u16`/`u32`/`u64` (`compiler/check/sig/node/export.blood:313-319`).
   - BIR nodes `BirOp.VolatileLoad { dst, addr, width: AtomWidth }` (`compiler/bir/bir_ops_gen.blood:238`) and `BirOp.VolatileStore { addr, val, width: AtomWidth }` (`bir_ops_gen.blood:242`), lowered in `compiler/cfg/emit_bir_ops/intrinsics.blood:743-746`.
   - LLVM lowering in `compiler/llvm/llvm_rt_glue.blood:480-489` emitting naturally aligned `load volatile <ity>` / `store volatile <ity>` with no `!noundef`/`!range`/alias metadata, guarded by `volatile_width_ok` (`llvm_rt_glue.blood:571-578` — updated in Patch 1 to allow `u8`/`u16`/`u32` and refuse `u64` on `TargetArch.RiscV32`).
   - `OpMemoryClass.Impure` and full optimizer retention tests in `compiler/llvm/volatile_tests.blood`.
2. **Atomic fences:** `IntrinsicId.AtomicFence` (`compiler/ir/intrinsics.blood:52`) -> `BirOp.AtomicFence { order }` (`bir_ops_gen.blood:170`) -> `fence <order>` (`llvm_rt_glue.blood:439-442`), exposed as `std.sync.fence(order)` (`std/sync/atomic.blood:29`).
3. **Generic attribute parser:** `SurfaceAttr` (`compiler/syntax/surface.blood:151-152`) and `parse_attrs` (`compiler/syntax/parse/attr.blood:4-23`) already parse arbitrary `@name(...)` attributes on functions, structs, enums, and constants.
4. **Bare-handler precedent (`signal_safe`):** `@c_fn(signal_safe: true)` (`compiler/resolve/items_more.blood:234-238` -> `DefFn.signal_safe` at `compiler/def.blood:78` -> `BirFunction.signal_safe` at `compiler/bir/types.blood:710` -> `compiler/llvm/unit/export.blood:1250`) already emits bare C-ABI wrappers with no trap firewall, export frame, arena, or TLS reads.
5. **Section & `@llvm.used` building blocks:** `push_cstr_linked` (`compiler/llvm/ir/preamble.blood:613-623`) already emits `, section "<name>"` on string globals, and `compiler/llvm/ir.blood:358-444, 956` (`used_row`, `push_sorted_used_list`) already coalesces `@llvm.used` / `@llvm.compiler.used`.

### What Is Missing
1. `std/ffi/ptr.blood:55-68` only provides **non-volatile** `Ptr.read`, `MutPtr.read`, and `MutPtr.write` (calling `std.rt.cell_load_at` / `cell_store_at`). Zero stdlib functions call `volatile_load_at` / `volatile_store_at`.
2. `DefFn`, `DefItem.Const` (`compiler/def.blood:46-84, 547-554`), `BirFunction`, `BirConstDef` (`compiler/bir/types.blood:697-723`), and `IrFnDef` (`compiler/llvm/ir.blood:47-60`) have no `section`, `used`, `naked`, or `interrupt` fields.
3. No device-memory fence (`fence iorw, iorw`), instruction fence (`fence.i`), or RISC-V CSR (`csrr`/`csrw`/`csrrs`/`csrrc`) intrinsics exist; `asm` only appears hardcoded inside compiler emitters (`crypto/probes.blood`, `simd/movemask.blood`).

---

## 2. Typed Volatile MMIO on `std.ffi.Ptr<T>` / `MutPtr<T>`

### 2.1 Stdlib API (`std/ffi/ptr.blood`)

Expose `volatile_read` and `volatile_write` directly on `Ptr<T>` and `MutPtr<T>`, gated by `needs { std.Unsafe }` and constrained to a sealed `MmioWord` trait implemented for `u8`, `u16`, `u32`, `u64`:

```blood
namespace std.ffi;

pub trait MmioWord: std.Copy {
    fn mmio_load(addr: u64) -> Self needs { std.Unsafe };
    fn mmio_store(addr: u64, val: Self) needs { std.Unsafe };
}

impl MmioWord for u8 {
    @inline pub fn mmio_load(addr: u64) -> u8 needs { std.Unsafe } { std.rt.volatile_load_at<u8>(addr) }
    @inline pub fn mmio_store(addr: u64, val: u8) needs { std.Unsafe } { std.rt.volatile_store_at<u8>(addr, val) }
}
// Identical impls for u16, u32, u64 (u64 fails closed at compile time on RV32 via volatile_width_ok)

pub fn Ptr.volatile_read<T: MmioWord>(p: Ptr<T>) -> T needs { std.Unsafe } {
    ffi_ptr_nonnull(p.addr)
    T.mmio_load(p.addr)
}

pub fn MutPtr.volatile_read<T: MmioWord>(p: MutPtr<T>) -> T needs { std.Unsafe } {
    ffi_ptr_nonnull(p.addr)
    T.mmio_load(p.addr)
}

pub fn MutPtr.volatile_write<T: MmioWord>(p: MutPtr<T>, val: T) needs { std.Unsafe } {
    ffi_ptr_nonnull(p.addr)
    T.mmio_store(p.addr, val)
}
```

### 2.2 Compiler Lowering Notes
- Because `std.rt.volatile_load_at` / `volatile_store_at` lower directly to `BirOp.VolatileLoad` / `BirOp.VolatileStore` (`compiler/cfg/emit_bir_ops/intrinsics.blood:743-746`), monomorphized `Ptr<u32>.volatile_read()` compiles to a single `load volatile i32, ptr %vlp, align 4` -> single RV32 `lw` instruction with zero wrapper overhead.
- On 32-bit targets (`PtrWidth.B32`), `llvm_rt_glue.blood:480-489` should narrow `inttoptr i64 %addr to ptr` via `trunc i64 %addr to i32` + `inttoptr i32 ... to ptr` (matching `split_ptr32` in `llvm_rt_prelude.blood:214`) so LLVM does not materialize 64-bit address arithmetic on RV32.
- For hardware with valid MMIO registers at address `0x0000_0000` (not applicable on ESP32 where peripherals start at `0x6000_0000`, but needed for Cortex-M / generic bare-metal), attach `"null-pointer-is-valid"="true"` to functions annotated `@naked` / `@interrupt` (resolving the comment in `llvm_rt_glue.blood:470-478`).

---

## 3. Linker Placement & Bare-Metal Function Attributes

### 3.1 Surface Syntax (`compiler/syntax/parse/attr.blood` — already parses!)

```blood
@section(".iram1.text")
@interrupt("machine")
pub fn gpio_isr() { ... }

@section(".rodata.vectors")
@used
pub const VECTOR_TABLE: [u32; 32] = [ ... ];

@section(".init.text")
@naked
@export("_start")
pub fn reset_entry() -> ! { ... }
```

### 3.2 End-to-End Compiler Pipeline Changes

| Stage | File & Type | New Fields / Behavior |
|---|---|---|
| **Resolve** | `compiler/resolve/items_more.blood:160-255`, `items.blood:1974-2137` | Validate `@section("<non-empty ASCII>")` (reject NUL/newline/quote), `@used` (no args), `@interrupt` (optional `"machine"` / `"supervisor"`), `@naked` (no args; requires `needs {}` and forbids locals/arena). Reject `@interrupt` on functions with non-empty params, non-unit return, `fails`, or `uses_arena`. |
| **Def IR** | `compiler/def.blood`: `DefFn` (L46-84) & `DefItem.Const` (L554) | Add `section: Option<str> = .None`, `used: bool = false`, `naked: bool = false`, `interrupt: Option<InterruptKind> = .None` (`enum InterruptKind { Machine, Supervisor }`) on `DefFn`; add `section: Option<str> = .None`, `used: bool = false` on `DefItem.Const`. |
| **CFG** | `compiler/cfg/cfg.blood:257-270` | Mirror `section`, `used`, `naked`, `interrupt` on CFG function header. |
| **BIR** | `compiler/bir/types.blood`: `BirFunction` (L697-714), `BirConstDef` (L723) | Add `section: Option<str> = .None`, `used: bool = false`, `naked: bool = false`, `interrupt: Option<InterruptKind> = .None` to `BirFunction`; add `section: Option<str> = .None`, `used: bool = false` to `BirConstDef`. Copy in `compiler/cfg/emit_bir/blocks.blood:433-434`. |
| **LLVM Fn** | `compiler/llvm/ir.blood`: `IrFnDef` (L47-60), `push_ir_fn_def_with_align` (L80-95) | Add `section: Option<str> = .None`, `naked: bool = false`, `interrupt: Option<InterruptKind> = .None`. Emit `section "<escaped>" ` before `#0`; emit `naked ` (and omit `entry_alloca:` / prologue) when `d.naked`; emit `"interrupt"="machine"` (or `"supervisor"`) attribute on LLVM RISC-V functions when `d.interrupt is .Some(...)` — reusing `signal_safe` rules so ISRs never touch trap firewalls, arenas, or TLS! |
| **LLVM Const** | `compiler/llvm/ir/unit_consts.blood:100-125` | When `BirConstDef.section is .Some(sec)`, append `, section "${llvm_bytes(sec)}"` before `, align N`. |
| **GC Retention** | `compiler/llvm/llvm_unit.blood:374`, `ir/unit_consts.blood` | When `used == true`, emit `used_row(sym)` into `ShardAssembly.used_syms` so `shard_finish` (`compiler/llvm/ir.blood:956`) appends it to `@llvm.used` (`SHF_GNU_RETAIN` / `--gc-sections` anchor). |

### 3.3 Interrupt Safety Contract
`@interrupt` implies the existing `signal_safe` discipline (`compiler/def.blood:78`, `compiler/llvm/unit/export.blood:1250`):
- **No dynamic allocation:** `@interrupt` implicitly requires `@budget(max_heap_allocs: 0)` (verified statically by Blood's existing budget checker!).
- **No arena or TLS:** Forbids `uses_arena` and TLS accesses.
- **RISC-V LLVM lowering:** Attaching `"interrupt"="machine"` on an LLVM function with `ccc` calling convention causes LLVM's RISC-V backend to save/restore all caller-saved registers (`ra`, `t0..t6`, `a0..a7`) and return via `mret` instead of `ret`.

---

## 4. Device Fences & RISC-V CSR Intrinsics

### 4.1 Device I/O & Instruction Fences
LLVM's generic `fence seq_cst` lowers on RV32 to `fence rw, rw` — which orders **memory** accesses, **not** MMIO device I/O (`i`/`o` bits)! ESP32 peripherals and DMA/interrupt-controller writes require `fence iorw, iorw`, and self-modifying/IRAM cache sync requires `fence.i`.

Add two `IntrinsicId` variants in `compiler/ir/intrinsics.blood` and corresponding `BirOp`s in `compiler/bir/bir_ops_gen.blood`:
- `std.arch.riscv.io_fence()` -> `BirOp.IoFence` -> on `TargetArch.RiscV32`: `call void asm sideeffect "fence iorw, iorw", "~{memory}"() nounwind` (on other arches: `fence seq_cst`).
- `std.arch.riscv.inst_fence()` -> `BirOp.InstFence` -> on `TargetArch.RiscV32`: `call void asm sideeffect "fence.i", "~{memory}"() nounwind`.

### 4.2 Typed RISC-V CSR Intrinsics (`needs { std.Unsafe }`)
Rather than exposing raw untyped inline assembly strings immediately, add a minimal closed set of constant-CSR intrinsics (requiring a compile-time constant `u16` CSR number `0x000..=0xFFF`, validated in `compiler/check/sig/node/export.blood`):

| Stdlib Intrinsic (`std.arch.riscv`) | BIR Op | LLVM IR Lowering (`TargetArch.RiscV32`) |
|---|---|---|
| `csr_read<const CSR: u16>() -> u32` | `BirOp.RiscvCsr { kind: .Read, csr, .. }` | `call i32 asm sideeffect "csrr $0, $1", "=r,i" (i32 <csr>) nounwind` |
| `csr_write<const CSR: u16>(val: u32)` | `BirOp.RiscvCsr { kind: .Write, csr, .. }` | `call void asm sideeffect "csrw $0, $1", "i,r" (i32 <csr>, i32 %val) nounwind` |
| `csr_set<const CSR: u16>(mask: u32) -> u32` | `BirOp.RiscvCsr { kind: .Set, csr, .. }` | `call i32 asm sideeffect "csrrs $0, $2, $1", "=r,r,i" (i32 %mask, i32 <csr>) nounwind` |
| `csr_clear<const CSR: u16>(mask: u32) -> u32` | `BirOp.RiscvCsr { kind: .Clear, csr, .. }` | `call i32 asm sideeffect "csrrc $0, $2, $1", "=r,r,i" (i32 %mask, i32 <csr>) nounwind` |
| `wfi()` | `BirOp.RiscvHint { kind: .Wfi }` | `call void asm sideeffect "wfi", ""() nounwind` |

This covers 100% of ESP32-C3/C6/P4 machine-mode control (`mstatus`, `mtvec`, `mie`, `mip`, `mcause`, `mepc`, `mcycle`, `pmpcfg*`, `pmpaddr*`, ESP32 CLIC/PLIC CSRs, and low-power `wfi` sleep) without introducing an unvalidated general-purpose inline-asm parser.
