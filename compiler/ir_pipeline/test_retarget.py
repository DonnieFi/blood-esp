#!/usr/bin/env python3
"""Unit tests for the blood-esp RV32IMAC IR retargeting and Hot-IRAM/Cold-Flash optimizer."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import retarget_rv32 as r


SAMPLE_BLOOD_SHARD = '''source_filename = "blood"
target datalayout = "e-m:e-p:32:32-p10:8:8-p20:8:8-i64:64-i128:128-n32:64-S128-ni:1:10:20"
target triple = "wasm32-unknown-unknown"
@__blood_buf_empty = external hidden global [8 x i8], align 64
@__blood_heap_allocs = external hidden thread_local global i64, align 8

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

define hidden fastcc noundef i8 @blood$demo_demo.main$def() inlinehint align 64 #0 {
entry:
  %tls = call ptr @llvm.threadlocal.address.p0(ptr @__blood_heap_allocs)
  call void @esp_uart_putc(i8 65)
  ret i8 0
}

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
    assert "thread_local" not in out
    assert "getelementptr i8, ptr @__blood_heap_allocs, i32 0" in out
    # Hot loop placed in IRAM with noinline cross-tier protection and compact align 4
    assert 'blood$demo_demo.hot_kernel$abc' in hot
    assert 'noinline #0 section ".iram1.text" align 4 {' in out
    # Cold main placed in Flash with optsize minsize and align 2
    assert 'blood$demo_demo.main$def' in cold
    assert 'optsize minsize noinline #0 section ".flash.text" align 2 {' in out
    # Comdat grammar preserved & small leaf helpers stay freely inlineable (no minsize/noinline!)
    assert 'alwaysinline #0 section ".flash.text" comdat {' in out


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


if __name__ == "__main__":
    test_retarget_hot_cold_and_grammar()
    test_flash_only_tiering()
    test_lld_command_flavor_handling()
    print("OK: all retarget_rv32 unit tests passed")
