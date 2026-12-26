#!/usr/bin/env python3
"""Unit tests for the blood-esp RV32IMAC IR retargeting and Hot-IRAM/Cold-Flash optimizer."""

import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import retarget_rv32 as r


SAMPLE_BLOOD_SHARD = '''source_filename = "blood"
target datalayout = "e-m:e-p:32:32-p10:8:8-p20:8:8-i64:64-i128:128-n32:64-S128-ni:1:10:20"
target triple = "wasm32-unknown-unknown"
@__blood_buf_empty = external hidden global [8 x i8], align 64
@__blood_heap_allocs = external hidden thread_local global i64, align 8
@.str.tl = private unnamed_addr constant [13 x i8] c"thread_local ", align 1

declare void @esp_uart_putc(i8)
declare i32 @llvm.wasm.memory.size.i32(i32)

define internal fastcc noundef i32 @blood$demo_demo.hot_kernel$abc(ptr noalias readonly nocapture %p, i64 %n) inlinehint align 64 #0 {
entry:
  br label %bb_1
bb_1:
  %c = icmp ult i64 0, %n
  br i1 %c, label %bb_2, label %bb_3
bb_2:
  br label %bb_1
bb_3:
  ret i32 42
}

define internal fastcc i32 @blood$demo_demo.byval_helper$111(ptr byval(i64) align 8 %arg) align 64 #0 {
entry:
  ret i32 1
}

define hidden fastcc noundef i8 @blood$iram_hot_cold_iram_hot_cold.main$def() inlinehint align 64 #0 {
entry:
  %tls = call ptr @llvm.threadlocal.address.p0(ptr noundef nonnull @__blood_heap_allocs)
  call void @esp_uart_putc(i8 65)
  ret i8 0
}

$__blood_drop_t_Str_123 = comdat any

define weak_odr hidden void @__blood_drop_t_Str_123(ptr nonnull nocapture %p) alwaysinline #0 comdat {
entry:
  ret void
}

attributes #0 = { nounwind "frame-pointer"="non-leaf" "target-cpu"="generic" "target-features"="+simd128" }
'''


def test_retarget_hot_cold_and_grammar() -> None:
    hot: list[str] = []
    cold: list[str] = []
    out, btraps, otraps = r.retarget_blood_shard(
        SAMPLE_BLOOD_SHARD,
        is_user_shard=True,
        tiering="auto",
        iram_patterns=[],
        flash_patterns=[],
        noinline_patterns=[],
        hot_funcs=hot,
        cold_funcs=cold,
        target_features="+32bit,+a,+c,+i,+m,+zicsr",
    )
    assert btraps == 0 and otraps == 0
    assert 'target triple = "riscv32-unknown-none-elf"' in out
    assert 'target datalayout = "e-m:e-p:32:32-i64:64-n32-S128"' in out
    assert '"frame-pointer"="none"' in out
    assert '"target-cpu"="generic-rv32"' in out
    assert '"target-features"="+32bit,+a,+c,+i,+m,+zicsr"' in out
    # Global thread_local removed, BUT string constant containing "thread_local " preserved intact!
    assert '@__blood_heap_allocs = external hidden global i64, align 8' in out
    assert 'c"thread_local "' in out
    assert '@__blood_buf_empty = external hidden global [8 x i8], align 64' in out
    assert "getelementptr i8, ptr @__blood_heap_allocs, i32 0" in out
    # Balanced-paren parameter attribute `byval(i64) align 8` preserved intact!
    assert 'define internal fastcc i32 @blood$demo_demo.byval_helper$111(ptr byval(i64) align 8 %arg) ' in out
    assert out.count("align 8") == 2  # global + byval param only (not duplicated in header)
    # Hot loop placed in IRAM with noinline cross-tier protection and compact align 4
    assert 'blood$demo_demo.hot_kernel$abc' in hot
    assert 'noinline #0 section ".iram1.text" align 4 {' in out
    # Namespace `iram_hot_cold` MUST NOT misclassify `main` as IRAM hot!
    assert 'blood$iram_hot_cold_iram_hot_cold.main$def' in cold
    assert 'blood$iram_hot_cold_iram_hot_cold.main$def' not in hot
    assert 'optsize minsize noinline #0 section ".flash.text" align 2 {' in out
    # Comdat grammar preserved & small leaf helpers stay freely inlineable
    assert 'alwaysinline #0 section ".flash.text" comdat {' in out
    # Unused wasm intrinsic declarations stay valid for llvm-link + verify before globaldce strips dead std fns
    assert "declare i32 @llvm.wasm.memory.size.i32(i32)" in out


def test_retarget_rejects_incompatible_c_abi_and_live_wasm() -> None:
    bad_abi = '''target triple = "wasm32-unknown-unknown"
declare void @c_takes_struct(ptr byval({ i32, i32 }) align 4 %s)
'''
    try:
        r.retarget_blood_shard(bad_abi, True, "auto", [], [], [], [], [])
        raise AssertionError("Expected RuntimeError for byval C FFI declaration")
    except RuntimeError as e:
        assert "Unsupported C FFI aggregate ABI" in str(e)

    bad_wasm = '''target triple = "wasm32-unknown-unknown"
declare i32 @llvm.wasm.memory.size.i32(i32)
define i32 @f() {
entry:
  %n = call i32 @llvm.wasm.memory.size.i32(i32 0)
  ret i32 %n
}
'''
    try:
        r.retarget_blood_shard(bad_wasm, True, "auto", [], [], [], [], [])
        raise AssertionError("Expected RuntimeError for live @llvm.wasm.* call")
    except RuntimeError as e:
        assert "Unsupported @llvm.wasm.*" in str(e)


def test_hot_callee_propagation() -> None:
    # A hot loop function calling a large non-loop helper should promote that helper to IRAM in auto mode.
    helper_body = "\n".join(f"  %v{k} = add i32 %x, {k}" for k in range(65))
    ir = f'''target triple = "wasm32-unknown-unknown"
define internal fastcc i32 @blood$b_b.stage_helper$11(i32 %x) #0 {{
entry:
{helper_body}
  ret i32 %v64
}}
define internal fastcc i32 @blood$b_b.run_pass$22(i32 %n) #0 {{
entry:
  br label %loop
loop:
  %i = phi i32 [ 0, %entry ], [ %ni, %loop ]
  %r = call fastcc i32 @blood$b_b.stage_helper$11(i32 %i)
  %ni = add i32 %i, 1
  %c = icmp ult i32 %ni, %n
  br i1 %c, label %loop, label %exit
exit:
  ret i32 %r
}}
attributes #0 = {{ nounwind }}
'''
    hot: list[str] = []
    cold: list[str] = []
    r.retarget_blood_shard(ir, True, "auto", [], [], [], hot, cold)
    assert "blood$b_b.run_pass$22" in hot
    assert "blood$b_b.stage_helper$11" in hot


def test_entry_extraction_matches_requested_entry() -> None:
    entry_ll = '''@.fn_1 = private constant { i32, i32 } { i32 1, i32 2 }, align 4
declare hidden fastcc void @blood$init_init.setup$aaa()
declare hidden fastcc noundef i8 @blood$app_app.main$bbb()
define i32 @main() {
entry:
  call fastcc void @blood$init_init.setup$aaa()
  %rc = call fastcc noundef i8 @blood$app_app.main$bbb()
  ret i32 0
}
'''
    sym, out = r.extract_entry_symbol_and_data(entry_ll, entry="app.main")
    assert sym == "@blood$app_app.main$bbb"
    assert "call fastcc noundef i8 @blood$app_app.main$bbb()" in out
    assert "@.fn_1 = private constant" in out

    try:
        r.extract_entry_symbol_and_data(entry_ll, entry="missing.main")
        raise AssertionError("Expected RuntimeError for missing entry")
    except RuntimeError as e:
        assert "not found" in str(e)


def test_flash_only_tiering() -> None:
    hot: list[str] = []
    cold: list[str] = []
    out, _, _ = r.retarget_blood_shard(
        SAMPLE_BLOOD_SHARD,
        is_user_shard=True,
        tiering="flash",
        iram_patterns=[],
        flash_patterns=[],
        noinline_patterns=[],
        hot_funcs=hot,
        cold_funcs=cold,
    )
    assert hot == []
    assert '.iram1.text' not in out


def test_lld_command_flavor_handling() -> None:
    ld_cmd = r.build_lld_cmd("/usr/bin/ld.lld", Path("esp32c6.ld"), [Path("a.o")], Path("out.elf"))
    assert "-flavor" not in ld_cmd
    assert ld_cmd[:3] == ["/usr/bin/ld.lld", "--gc-sections", "-T"]

    rust_cmd = r.build_lld_cmd("/opt/rust/bin/rust-lld", Path("esp32c6.ld"), [Path("a.o")], Path("out.elf"))
    assert rust_cmd[:4] == ["/opt/rust/bin/rust-lld", "-flavor", "gnu", "--gc-sections"]


def test_retargeted_ir_passes_llvm_verify() -> None:
    out, _, _ = r.retarget_blood_shard(
        SAMPLE_BLOOD_SHARD,
        is_user_shard=True,
        tiering="auto",
        iram_patterns=[],
        flash_patterns=[],
        noinline_patterns=[],
        hot_funcs=[],
        cold_funcs=[],
        target_features="+32bit,+a,+c,+i,+m,+zicsr",
    )
    # Add missing declaration for @llvm.threadlocal.address or strip isn't needed since call was lowered
    with tempfile.NamedTemporaryFile("w", suffix=".ll", delete=False) as tf:
        tf.write(out)
        p = Path(tf.name)
    try:
        res = subprocess.run(["opt", "-passes=verify", "-disable-output", str(p)], capture_output=True, text=True)
        assert res.returncode == 0, f"LLVM verify failed:\n{res.stderr}\nIR:\n{out}"
    finally:
        p.unlink(missing_ok=True)


if __name__ == "__main__":
    test_retarget_hot_cold_and_grammar()
    test_retarget_rejects_incompatible_c_abi_and_live_wasm()
    test_hot_callee_propagation()
    test_entry_extraction_matches_requested_entry()
    test_flash_only_tiering()
    test_lld_command_flavor_handling()
    test_retargeted_ir_passes_llvm_verify()
    print("OK: all retarget_rv32 unit tests passed")
