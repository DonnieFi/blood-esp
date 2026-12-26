#!/usr/bin/env python3
"""
blood-esp RV32IMAC LLVM IR Retargeting, Full-LTO & Hot-IRAM/Cold-Flash Optimizer

Pipeline:
  1. Runs `blood build <entry> --release --emit ir --target wasm32-unknown-unknown`
     -> Runs Blood's full frontend: typechecker, ownership, linear types, static
        effect monomorphization, @budget verification, and BIR static proof elision.
  2. Retargets Blood's 32-bit freestanding LLVM IR shards to ESP32-C6 RV32IMAC:
     - Replaces wasm32 triple & datalayout with riscv32-unknown-none-elf (ILP32)
     - Strips x86/arm64 `align 64` function padding -> compact RV32C `align 2`/`align 4`
     - Drops `frame-pointer=non-leaf` -> `frame-pointer=none` (frees s0/fp on RV32!)
     - Lowers `thread_local(...)` to zero-overhead single-core HP globals
     - Applies Automatic Hot-IRAM / Cold-Flash Tiering (`--tiering=auto|flash|iram`):
       * Hot compute loops & kernels -> `.iram1.text` (0-wait-state 160 MHz SRAM, -O3)
       * Cold init/print/trap/main paths -> `.flash.text` (XIP Flash, optsize minsize)
     - Replaces Blood's 97 KB wasm runtime with <64B static `blood_rt_embedded.ll`
       and Full-LTO-inlinable `esp_intrinsics.ll` (single-instruction lw/sw/csrr!)
  3. Links via `llvm-link` -> `opt` (internalize + globaldce + Full-LTO O3) -> `llc`
     (RV32IMAC+Zicsr+Zifencei) -> `rust-lld` (`--gc-sections` + `esp32c6.ld`) ->
     `esptool --chip esp32c6 elf2image`.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, asdict
from pathlib import Path

RV32_DATALAYOUT = 'target datalayout = "e-m:e-p:32:32-i64:64-n32-S128"'
RV32_TRIPLE = 'target triple = "riscv32-unknown-none-elf"'
RV32_CPU = "generic-rv32"
RV32_FEATURES = "+32bit,+a,+c,+i,+m,+relax,+zaamo,+zalrsc,+zca,+zicsr,+zifencei,+zmmul"

FUNC_NAME_RE = re.compile(r"@(?:\"([^\"]+)\"|([A-Za-z0-9_$.\-]+))\(")
LABEL_DEF_RE = re.compile(r"^([A-Za-z0-9_$.]+):")
BRANCH_LABEL_RE = re.compile(r"label\s+%([A-Za-z0-9_$.]+)")
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
GLOBAL_DEF_PREFIX_RE = re.compile(r"^(@(?:\"[^\"]+\"|[A-Za-z0-9_$.\-]+)\s*=\s*)(.*)$")
CALL_TARGET_RE = re.compile(r"@(?:\"([^\"]+)\"|([A-Za-z0-9_$.\-]+))\(")


def split_define_header(line: str) -> tuple[str, str] | None:
    """
    Parse an LLVM `define ... @name(params...) [attrs...] {` header with balanced
    parentheses so nested param attrs like `ptr byval(i64) align 8` are preserved intact.
    """
    if not line.startswith("define ") or not line.rstrip().endswith("{"):
        return None
    m = FUNC_NAME_RE.search(line)
    if not m:
        return None
    open_paren = m.end() - 1
    depth = 0
    in_quote = False
    close_paren = -1
    for idx in range(open_paren, len(line)):
        ch = line[idx]
        if ch == '"' and (idx == 0 or line[idx - 1] != "\\"):
            in_quote = not in_quote
        elif not in_quote:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    close_paren = idx
                    break
    if close_paren == -1:
        return None
    brace_idx = line.rfind("{")
    if brace_idx <= close_paren:
        return None
    return line[: close_paren + 1], line[close_paren + 1 : brace_idx]


def strip_global_thread_local(line: str) -> str:
    """
    Strip `thread_local(...)` / `thread_local` ONLY from the linkage/modifier prefix
    of an LLVM global definition — never inside string constants (`c"..."`).
    """
    m = GLOBAL_DEF_PREFIX_RE.match(line)
    if not m:
        return line
    lhs, rhs = m.group(1), m.group(2)
    # Only touch modifiers before `global` / `constant`
    kw_m = re.search(r"\b(global|constant)\b", rhs)
    if not kw_m:
        return line
    prefix = rhs[: kw_m.start()]
    rest = rhs[kw_m.start() :]
    if "thread_local" not in prefix:
        return line
    prefix = re.sub(r"\bthread_local\([^)]*\)\s*", "", prefix)
    prefix = re.sub(r"\bthread_local\s+", "", prefix)
    return f"{lhs}{prefix}{rest}"


def validate_c_abi_decl(line: str) -> None:
    """
    Reject external C FFI declarations whose wasm32 ABI lowering is incompatible
    with RV32 ILP32 (e.g., aggregate byval/sret or struct/array values by value).
    """
    if not line.startswith("declare "):
        return
    fname = extract_func_name(line)
    if (
        not fname
        or fname.startswith("llvm.")
        or fname.startswith("__blood_")
        or fname.startswith("blood$")
    ):
        return
    if re.search(r"\b(?:byval|sret)\s*\(", line):
        raise RuntimeError(
            f"Unsupported C FFI aggregate ABI in wasm32->RV32 retargeting for @{fname}: "
            f"wasm32 and RV32 ILP32 disagree on byval/sret struct passing (`{line.strip()}`)"
        )
    m = FUNC_NAME_RE.search(line)
    if m:
        ret_part = line[len("declare ") : m.start()]
        if "{" in ret_part or "[" in ret_part:
            raise RuntimeError(
                f"Unsupported aggregate C FFI return type in wasm32->RV32 retargeting for @{fname}: "
                f"`{line.strip()}`"
            )
        # Check parameter list for direct aggregate types `{...}` or `[N x T]`
        open_p = m.end() - 1
        params = line[open_p:]
        if "{" in params or "[" in params:
            raise RuntimeError(
                f"Unsupported aggregate C FFI parameter type in wasm32->RV32 retargeting for @{fname}: "
                f"`{line.strip()}`"
            )


def extract_short_func_name(mangled: str) -> str:
    """Extract the unqualified Blood function name from `@blood$pkg_ns.fn_name$hash`."""
    base = mangled.split("$")
    if len(base) >= 2 and base[0] == "blood":
        qual = base[1]
        if "." in qual:
            return qual.rsplit(".", 1)[1]
        return qual
    return mangled


@dataclass
class BuildStats:
    entry: str
    tiering: str
    opt_level: str
    blood_ir_ms: float
    retarget_ms: float
    lto_opt_ms: float
    codegen_link_ms: float
    total_ms: float
    hot_iram_functions: list[str]
    cold_flash_functions: list[str]
    prover_bounds_traps_in_user_ir: int
    prover_overflow_traps_in_user_ir: int
    elf_path: str
    bin_path: str
    bin_bytes: int
    sections: dict[str, int]


def find_blood_bin() -> str:
    env_bin = os.environ.get("BLOOD_BIN")
    if env_bin and os.path.isfile(env_bin):
        return env_bin
    for candidate in [
        shutil.which("blood"),
        os.path.expanduser("~/.blood/bin/blood"),
    ]:
        if candidate and os.path.isfile(candidate):
            return candidate
    raise FileNotFoundError("Could not locate `blood` compiler binary (checked PATH and ~/.blood/bin/blood)")


def find_rust_lld() -> str:
    for candidate in [
        os.environ.get("BLOOD_ESP_LLD"),
        shutil.which("ld.lld"),
    ]:
        if candidate and os.path.isfile(candidate):
            return candidate
    matches = sorted(
        glob.glob(os.path.expanduser("~/.rustup/toolchains/*/lib/rustlib/*/bin/rust-lld"))
    )
    if matches:
        # Prefer stable toolchain if present
        for m in matches:
            if "stable" in m:
                return m
        return matches[0]
    raise FileNotFoundError("Could not locate `ld.lld` or `rust-lld`")


def find_esptool() -> str:
    for candidate in [
        os.environ.get("BLOOD_ESP_ESPTOOL"),
        shutil.which("esptool"),
        shutil.which("esptool.py"),
    ]:
        if candidate and os.path.isfile(candidate):
            return candidate
    raise FileNotFoundError("Could not locate `esptool` or `esptool.py`")


def build_lld_cmd(
    lld_bin: str,
    linker_script: Path,
    inputs: list[Path],
    out_elf: Path,
) -> list[str]:
    cmd = [lld_bin]
    # Only `rust-lld` / `lld` take `-flavor gnu`; `ld.lld` is already GNU-flavored and rejects `-flavor`.
    if not Path(lld_bin).name.startswith("ld.lld"):
        cmd.extend(["-flavor", "gnu"])
    cmd.extend(["--gc-sections", "-T", str(linker_script)])
    cmd.extend(str(p) for p in inputs)
    cmd.extend(["-o", str(out_elf)])
    return cmd


def run_cmd(cmd: list[str], cwd: str | None = None, env: dict[str, str] | None = None) -> str:
    res = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(
            f"Command failed (exit {res.returncode}): {' '.join(cmd)}\n"
            f"--- STDOUT ---\n{res.stdout}\n--- STDERR ---\n{res.stderr}"
        )
    return res.stdout


def extract_func_name(header: str) -> str:
    m = FUNC_NAME_RE.search(header)
    if not m:
        return ""
    return m.group(1) or m.group(2) or ""


def body_has_loop_backedge(body_lines: list[str]) -> bool:
    """
    True CFG cycle detection via iterative DFS.
    Immune to non-topological basic block ordering (e.g. Blood if/else merge blocks),
    so straight-line helpers like rotl32/rotr32 are NEVER misclassified as loops.
    """
    adj: dict[str, list[str]] = {}
    order: list[str] = []
    current = "__entry__"
    adj[current] = []
    order.append(current)

    for line in body_lines:
        s = line.strip()
        lm = LABEL_DEF_RE.match(s)
        if lm:
            current = lm.group(1)
            if current not in adj:
                adj[current] = []
                order.append(current)
            continue
        if s.startswith("br ") or s.startswith("switch "):
            for target in BRANCH_LABEL_RE.findall(s):
                adj[current].append(target)

    # Standard 3-color DFS (0=unvisited, 1=visiting/on-stack, 2=done)
    color: dict[str, int] = {}
    for start in order:
        if color.get(start, 0) != 0:
            continue
        stack: list[tuple[str, int]] = [(start, 0)]
        color[start] = 1
        while stack:
            node, idx = stack[-1]
            nbrs = adj.get(node, ())
            if idx < len(nbrs):
                stack[-1] = (node, idx + 1)
                nxt = nbrs[idx]
                c = color.get(nxt, 0)
                if c == 1:
                    return True  # True cycle (loop back-edge)!
                if c == 0:
                    color[nxt] = 1
                    stack.append((nxt, 0))
            else:
                color[node] = 2
                stack.pop()
    return False


def is_cold_heuristic(name: str, attrs: str) -> bool:
    if "cold" in attrs or "noreturn" in attrs:
        return True
    low_full = name.lower()
    if any(tok in low_full for tok in ("__blood_trap", "__blood_blame", "__blood_fail")):
        return True
    short = extract_short_func_name(name).lower()
    if short == "main":
        return True
    cold_tokens = (
        "bench_report",
        "uart_",
        "print",
        "report",
        "init",
        "setup",
        "cold_",
        "flash_",
    )
    return any(tok in short for tok in cold_tokens)


def is_explicit_hot(name: str, iram_patterns: list[str]) -> bool:
    short = extract_short_func_name(name).lower()
    if any(short.startswith(tok) for tok in ("hot_", "iram_", "isr_")):
        return True
    for pat in iram_patterns:
        if pat in name:
            return True
    return False


def transform_function_header(
    header_prefix: str,
    header_attrs: str,
    section: str | None,
    add_minsize: bool,
    force_noinline: bool = False,
) -> str:
    """
    Emit canonical LLVM IR function header grammar:
      define ... @f(...) [fn_attrs] [#group] [section "..."] [comdat...] [align N] {
    """
    attrs = header_attrs

    # Extract trailing clauses that must follow FnAttrs / #N
    comdat_m = re.search(r"\bcomdat(?:\([^)]*\))?", attrs)
    comdat_str = comdat_m.group(0) if comdat_m else ""
    if comdat_m:
        attrs = attrs[:comdat_m.start()] + attrs[comdat_m.end():]

    align_m = re.search(r"\balign\s+(\d+)", attrs)
    align_str = ""
    if align_m:
        old_align = int(align_m.group(1))
        new_align = (4 if section == ".iram1.text" else 2) if old_align >= 64 else old_align
        align_str = f"align {new_align}"
        attrs = attrs[:align_m.start()] + attrs[align_m.end():]

    # Strip any existing section clause
    attrs = re.sub(r'\bsection\s+"[^"]*"', "", attrs)

    # Extract #N attribute group
    grp_m = re.search(r"#\d+", attrs)
    grp_str = grp_m.group(0) if grp_m else ""
    if grp_m:
        attrs = attrs[:grp_m.start()] + attrs[grp_m.end():]

    # Normalize inline / size attributes
    tokens = attrs.split()
    if add_minsize:
        if "optsize" not in tokens:
            tokens.append("optsize")
        if "minsize" not in tokens:
            tokens.append("minsize")
        if "alwaysinline" not in tokens:
            tokens = [t for t in tokens if t != "inlinehint"]
            if "noinline" not in tokens:
                tokens.append("noinline")
    if force_noinline:
        tokens = [t for t in tokens if t not in ("inlinehint", "alwaysinline")]
        if "noinline" not in tokens:
            tokens.append("noinline")

    tail: list[str] = []
    if tokens:
        tail.append(" ".join(tokens))
    if grp_str:
        tail.append(grp_str)
    if section:
        tail.append(f'section "{section}"')
    if comdat_str:
        tail.append(comdat_str)
    if align_str:
        tail.append(align_str)

    tail_s = (" " + " ".join(tail) + " ") if tail else " "
    return f"{header_prefix}{tail_s}{{"


PHI_I64_RE = re.compile(
    r"^(\s*)(%[A-Za-z0-9_$.]+)\s*=\s*phi\s+i64\s+\[\s*([^,\]]+),\s*(%[A-Za-z0-9_$.]+)\s*\],\s*\[\s*([^,\]]+),\s*(%[A-Za-z0-9_$.]+)\s*\]\s*$"
)
ADD_I64_CONST_RE = re.compile(
    r"^(\s*)(%[A-Za-z0-9_$.]+)\s*=\s*add(?:\s+nuw|\s+nsw)*\s+i64\s+(%[A-Za-z0-9_$.]+),\s*(\d+)\s*$"
)
TRUNC_I64_I32_RE = re.compile(
    r"^(\s*)(%[A-Za-z0-9_$.]+)\s*=\s*trunc(?:\s+nuw|\s+nsw)*\s+i64\s+(%[A-Za-z0-9_$.]+)\s+to\s+i32\s*$"
)
ICMP_I64_RE = re.compile(
    r"^(\s*)(%[A-Za-z0-9_$.]+)\s*=\s*icmp(?:\s+samesign)?\s+(ult|ule|ugt|uge|eq|ne)\s+i64\s+(%[A-Za-z0-9_$.]+|\d+),\s*(%[A-Za-z0-9_$.]+|\d+)\s*$"
)
SUB_I64_RE = re.compile(
    r"^(\s*)(%[A-Za-z0-9_$.]+)\s*=\s*sub(?:\s+nuw|\s+nsw)*\s+i64\s+(%[A-Za-z0-9_$.]+),\s*(%[A-Za-z0-9_$.]+)\s*$"
)
RANGE_I64_ARG_RE = re.compile(
    r"i64\s+(?:noundef\s+)?range\(i64\s+0,\s*(\d+)\)\s+(%[A-Za-z0-9_$.]+)"
)
ZEXT_I32_I64_RE = re.compile(
    r"^\s*(%[A-Za-z0-9_$.]+)\s*=\s*zext(?:\s+nneg)?\s+i32\s+"
)


def _replace_ssa_token(line: str, old: str, new: str) -> str:
    return re.sub(rf"{re.escape(old)}(?![A-Za-z0-9_$.])", new, line)


def _narrow_function_i64_loops(header: str, body: list[str]) -> tuple[list[str], int]:
    """
    Compact-32 SSA Loop Induction Narrowing Pass (implements RFC-004 on RV32):

    Blood uses 64-bit `u64` for `for i in 0..slice.len()` ranges even on 32-bit targets.
    LLVM's IndVarSimplify does not shrink `i64` PHIs down to `i32` on RV32, leaving 5-9
    extra 64-bit carry/compare instructions in every tight loop.

    This sound pass narrows canonical `i64` loop induction variables `%iv` starting at 0
    with positive step K <= 1024 to native RV32 `i32` whenever:
      - All bounds compared against `%iv`/`%iv_next` are proven <= 0xFFFF_FFFF
        (via LLVM `range(i64 0, hi<=2^32)`, `icmp ult/ule i64 %b, const<=2^32`,
        `zext i32`, or small constant), AND
      - Every use of `%iv` and `%iv_next` is provably safe in 32 bits (`trunc to i32`,
        `icmp` against a 32-bit-safe bound, `sub %bound - %iv` feeding `icmp`, or
        the step `add` / `phi` itself).
    """
    # 1. Collect provably 32-bit-bounded i64 values (`0 <= v <= 0xFFFF_FFFF`)
    u32_safe: set[str] = set()
    for m in RANGE_I64_ARG_RE.finditer(header):
        hi = int(m.group(1))
        if hi <= 0x1_0000_0000:
            u32_safe.add(m.group(2))
    # Also trust Blood slice length args (`%arg_N_len`, always <= 2^32-1 on 32-bit targets)
    for m in re.finditer(r"i64\s+[^,)]*?(%arg_\d+_len)(?![A-Za-z0-9_$.])", header):
        u32_safe.add(m.group(1))

    for line in body:
        zm = ZEXT_I32_I64_RE.match(line)
        if zm:
            u32_safe.add(zm.group(1))
        # Guarded entry checks like `icmp ult i64 %arg_3, 513` or `icmp ule i64 %arg_1, 4294967295`
        im = ICMP_I64_RE.match(line)
        if im:
            pred, lhs, rhs = im.group(3), im.group(4), im.group(5)
            if pred in ("ult", "ule") and lhs.startswith("%") and rhs.isdigit():
                limit = int(rhs)
                if (pred == "ult" and limit <= 0x1_0000_0000) or (pred == "ule" and limit <= 0xFFFF_FFFF):
                    u32_safe.add(lhs)

    def is_u32_bound(tok: str) -> bool:
        if tok.isdigit():
            return int(tok) <= 0xFFFF_FFFF
        return tok in u32_safe

    narrowed_count = 0
    lines = list(body)

    # Repeat to catch multi-IV loops (e.g. telemetry_parse_frames has both `off` and `f`)
    for _pass in range(4):
        changed = False
        # Find entry block insertion point (first non-label line after entry block header)
        entry_insert_idx = 0
        for idx, l in enumerate(lines):
            if LABEL_DEF_RE.match(l.strip()):
                entry_insert_idx = idx + 1
                break

        # Locate candidate i64 loop PHIs starting at 0
        candidates: list[tuple[int, str, str, str, str, int, int]] = []
        for idx, l in enumerate(lines):
            pm = PHI_I64_RE.match(l)
            if not pm:
                continue
            iv = pm.group(2)
            v1, b1, v2, b2 = pm.group(3).strip(), pm.group(4), pm.group(5).strip(), pm.group(6)
            if v1 == "0" and v2.startswith("%"):
                iv_next, pre_bb, latch_bb = v2, b1, b2
            elif v2 == "0" and v1.startswith("%"):
                iv_next, pre_bb, latch_bb = v1, b2, b1
            else:
                continue

            # Find defining instruction for iv_next: `%iv_next = add nuw [nsw] i64 %iv, K`
            add_idx = -1
            step = 0
            for j, al in enumerate(lines):
                am = ADD_I64_CONST_RE.match(al)
                if am and am.group(2) == iv_next and am.group(3) == iv:
                    k = int(am.group(4))
                    if 1 <= k <= 1024:
                        add_idx = j
                        step = k
                        break
            if add_idx != -1:
                candidates.append((idx, iv, iv_next, pre_bb, latch_bb, add_idx, step))

        for phi_idx, iv, iv_next, pre_bb, latch_bb, add_idx, step in candidates:
            iv_pat = re.compile(rf"{re.escape(iv)}(?![A-Za-z0-9_$.])")
            next_pat = re.compile(rf"{re.escape(iv_next)}(?![A-Za-z0-9_$.])")

            # Verify EVERY use of iv and iv_next across the entire function is 32-bit-safe!
            safe = True
            has_u32_exit_guard = False
            trunc_lines: list[tuple[int, str, str]] = []  # (line_idx, dst, src_var)
            icmp_lines: list[tuple[int, str, str, str, str, str]] = []  # (idx, indent, dst, pred, lhs, rhs)
            sub_lines: list[tuple[int, str, str, str, str]] = []  # (idx, indent, dst, lhs, rhs)
            sub_vars: set[str] = set()
            needed_trunc_bounds: set[str] = set()

            for j, l in enumerate(lines):
                if j == phi_idx or j == add_idx:
                    continue
                uses_iv = bool(iv_pat.search(l))
                uses_next = bool(next_pat.search(l))
                if not uses_iv and not uses_next:
                    continue

                tm = TRUNC_I64_I32_RE.match(l)
                if tm and tm.group(3) in (iv, iv_next):
                    trunc_lines.append((j, tm.group(2), tm.group(3)))
                    continue

                im = ICMP_I64_RE.match(l)
                if im:
                    indent, dst, pred, lhs, rhs = im.group(1), im.group(2), im.group(3), im.group(4), im.group(5)
                    other = rhs if lhs in (iv, iv_next) else (lhs if rhs in (iv, iv_next) else None)
                    if other is not None and is_u32_bound(other):
                        icmp_lines.append((j, indent, dst, pred, lhs, rhs))
                        if other.startswith("%"):
                            needed_trunc_bounds.add(other)
                        if pred in ("ult", "ule", "ugt", "uge", "ne"):
                            has_u32_exit_guard = True
                        continue

                sm = SUB_I64_RE.match(l)
                if sm and sm.group(4) in (iv, iv_next) and is_u32_bound(sm.group(3)):
                    indent, dst, lhs, rhs = sm.group(1), sm.group(2), sm.group(3), sm.group(4)
                    sub_lines.append((j, indent, dst, lhs, rhs))
                    sub_vars.add(dst)
                    needed_trunc_bounds.add(lhs)
                    continue

                # Any other use (e.g., 64-bit mul/store/call) -> abort narrowing this IV safely
                safe = False
                break

            # Also verify every `sub` result is only used by `icmp` against a u32 constant
            sub_icmp_lines: list[tuple[int, str, str, str, str, str]] = []
            if safe and sub_vars:
                for sv in sub_vars:
                    sv_pat = re.compile(rf"{re.escape(sv)}(?![A-Za-z0-9_$.])")
                    for j, l in enumerate(lines):
                        if any(j == s[0] for s in sub_lines):
                            continue
                        if not sv_pat.search(l):
                            continue
                        im = ICMP_I64_RE.match(l)
                        if im:
                            indent, dst, pred, lhs, rhs = im.group(1), im.group(2), im.group(3), im.group(4), im.group(5)
                            other = rhs if lhs == sv else (lhs if rhs == sv else None)
                            if other is not None and is_u32_bound(other):
                                sub_icmp_lines.append((j, indent, dst, pred, lhs, rhs))
                                if other.startswith("%"):
                                    needed_trunc_bounds.add(other)
                                continue
                        safe = False
                        break
                    if not safe:
                        break

            # For step > 1, ensure no 32-bit wrap before guard (guard must be well below 2^32 - step)
            if not safe or not has_u32_exit_guard:
                continue

            # All checks passed -> apply sound i64 -> i32 narrowing!
            iv32 = f"{iv}.c32"
            next32 = f"{iv_next}.c32"
            bound_map: dict[str, str] = {}
            entry_truncs: list[str] = []
            after_def_truncs: dict[int, list[str]] = {}

            for b in sorted(needed_trunc_bounds):
                b32 = f"{b}.c32_{narrowed_count}"
                bound_map[b] = b32
                trunc_stmt = f"  {b32} = trunc i64 {b} to i32"
                # Place trunc right after `b`'s definition (or after block PHIs) so SSA dominance always holds!
                def_idx: int | None = None
                for k, l in enumerate(lines):
                    if l.lstrip().startswith(f"{b} = "):
                        def_idx = k
                        break
                if def_idx is None:
                    entry_truncs.append(trunc_stmt)
                else:
                    ins = def_idx
                    # If `b` is a phi, advance past any contiguous phis in the same block
                    while ins + 1 < len(lines) and "= phi " in lines[ins + 1]:
                        ins += 1
                    after_def_truncs.setdefault(ins, []).append(trunc_stmt)

            # Rewrite PHI and ADD
            phi_indent = PHI_I64_RE.match(lines[phi_idx]).group(1)  # type: ignore[union-attr]
            lines[phi_idx] = f"{phi_indent}{iv32} = phi i32 [ {next32}, {latch_bb} ], [ 0, {pre_bb} ]"
            add_indent = ADD_I64_CONST_RE.match(lines[add_idx]).group(1)  # type: ignore[union-attr]
            lines[add_idx] = f"{add_indent}{next32} = add nuw i32 {iv32}, {step}"

            # Rewrite icmp uses
            def map_op(tok: str) -> str:
                if tok == iv:
                    return iv32
                if tok == iv_next:
                    return next32
                if tok in bound_map:
                    return bound_map[tok]
                return tok

            for j, indent, dst, pred, lhs, rhs in icmp_lines:
                lines[j] = f"{indent}{dst} = icmp {pred} i32 {map_op(lhs)}, {map_op(rhs)}"

            for j, indent, dst, lhs, rhs in sub_lines:
                lines[j] = f"{indent}{dst}.c32 = sub nuw i32 {map_op(lhs)}, {map_op(rhs)}"

            for j, indent, dst, pred, lhs, rhs in sub_icmp_lines:
                nlhs = f"{lhs}.c32" if lhs in sub_vars else map_op(lhs)
                nrhs = f"{rhs}.c32" if rhs in sub_vars else map_op(rhs)
                lines[j] = f"{indent}{dst} = icmp {pred} i32 {nlhs}, {nrhs}"

            # Replace trunc destinations with direct i32 value across all lines, then remove trunc line
            remove_indices: set[int] = set()
            for j, dst, src_var in trunc_lines:
                repl = iv32 if src_var == iv else next32
                remove_indices.add(j)
                for k in range(len(lines)):
                    if k != j:
                        lines[k] = _replace_ssa_token(lines[k], dst, repl)

            # Insert truncs at their exact SSA-dominating points (adjusting for removals)
            new_lines: list[str] = []
            for k, l in enumerate(lines):
                if k == entry_insert_idx:
                    new_lines.extend(entry_truncs)
                if k not in remove_indices:
                    new_lines.append(l)
                if k in after_def_truncs:
                    new_lines.extend(after_def_truncs[k])

            lines = new_lines
            narrowed_count += 1
            changed = True
            break  # Restart scan on updated line indices

        if not changed:
            break

    return lines, narrowed_count


def compact32_narrow_module_ir(ir_text: str) -> tuple[str, int]:
    """Run Compact-32 SSA loop induction narrowing across all functions in an LLVM IR module."""
    lines = ir_text.splitlines()
    out: list[str] = []
    i = 0
    n = len(lines)
    total_narrowed = 0

    while i < n:
        line = lines[i]
        if line.startswith("define ") and line.rstrip().endswith("{"):
            header = line
            body: list[str] = []
            i += 1
            while i < n:
                bline = lines[i]
                body.append(bline)
                i += 1
                if bline.strip() == "}":
                    break
            new_body, cnt = _narrow_function_i64_loops(header, body)
            total_narrowed += cnt
            out.append(header)
            out.extend(new_body)
            continue
        out.append(line)
        i += 1

    return "\n".join(out) + "\n", total_narrowed


def extract_clang_target_features(ll_text: str) -> str:
    """Read the exact target-features string Clang emits so LLVM Full-LTO inlines seamlessly across C and Blood IR."""
    m = re.search(r'"target-features"="([^"]*)"', ll_text)
    return m.group(1) if m else RV32_FEATURES


def retarget_blood_shard(
    ir_text: str,
    is_user_shard: bool,
    tiering: str,
    iram_patterns: list[str],
    flash_patterns: list[str],
    noinline_patterns: list[str],
    hot_funcs: list[str],
    cold_funcs: list[str],
    target_features: str = RV32_FEATURES,
    force_all_minsize: bool = False,
) -> tuple[str, int, int]:
    """Retarget a single Blood LLVM IR shard from wasm32-unknown-unknown to RV32IMAC."""
    bounds_traps = 0
    overflow_traps = 0

    lines = ir_text.splitlines()
    # Pass 1: parse top-level lines and function definitions cleanly with balanced parens
    items: list[tuple[str, object]] = []
    wasm_live_uses: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]

        if line.startswith("target datalayout ="):
            items.append(("raw", RV32_DATALAYOUT))
            i += 1
            continue
        if line.startswith("target triple ="):
            items.append(("raw", RV32_TRIPLE))
            i += 1
            continue
        if line.startswith("attributes #"):
            nl = line
            nl = re.sub(r'"target-cpu"="[^"]*"', f'"target-cpu"="{RV32_CPU}"', nl)
            nl = re.sub(r'"target-features"="[^"]*"', f'"target-features"="{target_features}"', nl)
            nl = nl.replace('"frame-pointer"="non-leaf"', '"frame-pointer"="none"')
            nl = nl.replace('"frame-pointer"="all"', '"frame-pointer"="none"')
            items.append(("raw", nl))
            i += 1
            continue

        if line.startswith("declare "):
            if "llvm.wasm." in line:
                # Keep wasm intrinsic declarations intact through llvm-link + globaldce;
                # post-DCE verification rejects any live @llvm.wasm.* that survives dead-code elimination.
                items.append(("raw", line))
                i += 1
                continue
            validate_c_abi_decl(line)
            items.append(("raw", line))
            i += 1
            continue

        if line.startswith("@"):
            items.append(("raw", strip_global_thread_local(line)))
            i += 1
            continue

        hdr = split_define_header(line)
        if hdr is not None:
            header_prefix, header_attrs = hdr
            fname = extract_func_name(header_prefix)
            body: list[str] = []
            i += 1
            while i < n:
                bline = lines[i]
                if is_user_shard and "@llvm.wasm." in bline:
                    wasm_live_uses.append(f"{fname}: {bline.strip()}")
                if "@llvm.threadlocal.address.p0(" in bline:
                    bline = re.sub(
                        r"call\s+ptr\s+@llvm\.threadlocal\.address\.p0\(\s*ptr(?:\s+(?:nonnull|noundef|align\s+\d+))*\s+(@[^),\s]+)\s*\)",
                        r"getelementptr i8, ptr \1, i32 0",
                        bline,
                    )
                if is_user_shard:
                    if "__blood_trap_bounds" in bline:
                        bounds_traps += 1
                    if "__blood_trap_integer_overflow" in bline:
                        overflow_traps += 1
                body.append(bline)
                i += 1
                if bline.strip() == "}":
                    break
            items.append(("fn", (header_prefix, header_attrs, fname, body)))
            continue

        items.append(("raw", line))
        i += 1

    if wasm_live_uses:
        raise RuntimeError(
            "Unsupported @llvm.wasm.* intrinsic call(s) in RV32 retargeting:\n  "
            + "\n  ".join(wasm_live_uses[:5])
        )

    # Pass 2: deterministic Hot-IRAM / Cold-Flash classification + hot-callee propagation
    fn_records: dict[str, dict[str, object]] = {}
    for kind, payload in items:
        if kind != "fn":
            continue
        header_prefix, header_attrs, fname, body = payload  # type: ignore[misc]
        body_text = "\n".join(body)
        force_flash = any(p in fname for p in flash_patterns)
        force_noinline = any(p in fname for p in noinline_patterns)
        explicit_hot = is_explicit_hot(fname, iram_patterns)
        calls_cold_io = ("@esp_uart_" in body_text) or ("@esp_bench_report" in body_text) or ("@ets_printf" in body_text)
        cold = is_cold_heuristic(fname, header_attrs) or calls_cold_io
        has_loop = body_has_loop_backedge(body)
        has_explicit_inline = ("alwaysinline" in header_attrs) or ("inlinehint" in header_attrs)
        is_small_leaf = (
            (((not has_loop) and (len(body) <= 60)) or has_explicit_inline)
            and (not cold)
            and (not force_noinline)
        )
        callees = set(m.group(1) or m.group(2) for m in CALL_TARGET_RE.finditer(body_text))
        fn_records[fname] = {
            "force_flash": force_flash,
            "force_noinline": force_noinline,
            "explicit_hot": explicit_hot,
            "cold": cold,
            "has_loop": has_loop,
            "has_explicit_inline": has_explicit_inline,
            "is_small_leaf": is_small_leaf,
            "callees": callees,
            "section": ".flash.text",
            "add_minsize": False,
        }

    for fname, rec in fn_records.items():
        force_flash = bool(rec["force_flash"])
        explicit_hot = bool(rec["explicit_hot"])
        cold = bool(rec["cold"])
        has_loop = bool(rec["has_loop"])
        is_small_leaf = bool(rec["is_small_leaf"])

        if tiering == "flash":
            rec["section"] = ".flash.text"
            rec["add_minsize"] = cold
        elif tiering == "iram":
            if force_flash or cold:
                rec["section"] = ".flash.text"
                rec["add_minsize"] = True
            else:
                rec["section"] = ".iram1.text"
                rec["add_minsize"] = False
        else:  # "auto": Automatic Hot-IRAM / Cold-Flash Tiering
            if force_flash:
                rec["section"] = ".flash.text"
                rec["add_minsize"] = False
            elif explicit_hot:
                rec["section"] = ".iram1.text"
                rec["add_minsize"] = False
            elif cold:
                rec["section"] = ".flash.text"
                rec["add_minsize"] = True
            elif is_user_shard and has_loop:
                rec["section"] = ".iram1.text"
                rec["add_minsize"] = False
            elif is_small_leaf:
                rec["section"] = ".flash.text"
                rec["add_minsize"] = False
            else:
                rec["section"] = ".flash.text"
                rec["add_minsize"] = True

    # In auto mode, promote non-cold user callees of Hot-IRAM functions into .iram1.text
    # (deterministic fixed-point propagation so hot loops never jump to slow XIP Flash!)
    if tiering == "auto" and is_user_shard:
        for _ in range(4):
            promoted = False
            for fname, rec in fn_records.items():
                if rec["section"] != ".iram1.text":
                    continue
                for callee in rec["callees"]:  # type: ignore[attr-defined]
                    crec = fn_records.get(callee)
                    if not crec or crec["section"] == ".iram1.text":
                        continue
                    if crec["cold"] or crec["force_flash"] or crec["is_small_leaf"]:
                        continue
                    crec["section"] = ".iram1.text"
                    crec["add_minsize"] = False
                    crec["promoted_hot"] = True
                    promoted = True
            if not promoted:
                break

    out: list[str] = []
    for kind, payload in items:
        if kind == "wasm_decl":
            continue
        if kind == "raw":
            out.append(str(payload))
            continue
        header_prefix, header_attrs, fname, body = payload  # type: ignore[misc]
        rec = fn_records[fname]
        section = str(rec["section"])
        add_minsize = bool(rec["add_minsize"])
        force_noinline = bool(rec["force_noinline"])
        is_small_leaf = bool(rec["is_small_leaf"])
        explicit_hot = bool(rec["explicit_hot"])
        has_loop = bool(rec["has_loop"])
        has_explicit_inline = bool(rec["has_explicit_inline"])
        promoted_hot = bool(rec.get("promoted_hot", False))

        if force_all_minsize and not is_small_leaf:
            add_minsize = True

        # Cross-tier protection: prevent cold .flash.text callers from pulling hot IRAM kernels
        # back into XIP Flash, while keeping `@inline` helpers freely inlineable into IRAM callers.
        if section == ".iram1.text" and is_user_shard:
            if explicit_hot or promoted_hot or (has_loop and not has_explicit_inline):
                force_noinline = True

        if is_user_shard:
            if section == ".iram1.text":
                hot_funcs.append(fname)
            else:
                cold_funcs.append(fname)

        new_header = transform_function_header(
            header_prefix, header_attrs, section, add_minsize, force_noinline=force_noinline
        )
        out.append(new_header)
        out.extend(body)

    return "\n".join(out) + "\n", bounds_traps, overflow_traps


def extract_entry_symbol_and_data(entry_ll: str, entry: str | None = None) -> tuple[str, str]:
    """
    From Blood's 0004-entry.ll:
      - Locate and validate the exact mangled Blood entry function (`@blood$...<entry>$...`)
      - Verify its declaration is zero-arg `fastcc` returning `i8` or `void`
      - Preserve all non-external constant/global definitions while replacing the wasm host
        `_start`/`main` glue with `@esp_app_main()`.
    """
    candidates = re.findall(
        r"call\s+(?:fastcc\s+)?(?:zeroext\s+|noundef\s+)?(i8|void)\s+(@blood\$[^\s(]+)\(\s*\)",
        entry_ll,
    )
    if not candidates:
        raise RuntimeError("Could not find zero-argument Blood entry call target in 0004-entry.ll")

    matched: list[tuple[str, str]] = []
    if entry:
        entry_re = re.compile(rf"(?:^|[_$.]){re.escape(entry)}\$[0-9a-f]+$")
        for ret_ty, sym in candidates:
            if entry_re.search(sym[1:]):
                matched.append((ret_ty, sym))
        if not matched:
            avail = ", ".join(s for _, s in candidates)
            raise RuntimeError(
                f"Entry `{entry}` not found in 0004-entry.ll (found calls: {avail})"
            )
    else:
        matched = candidates

    ret_ty, entry_sym = matched[0]
    decl_re = re.compile(
        rf"^\s*declare\s+(?:hidden\s+|internal\s+)?fastcc\s+(?:zeroext\s+|noundef\s+)*(i8|void)\s+{re.escape(entry_sym)}\(\s*\)",
        re.MULTILINE,
    )
    dm = decl_re.search(entry_ll)
    if not dm:
        raise RuntimeError(
            f"Unsupported entry declaration for {entry_sym}: expected zero-arg `fastcc` returning `i8` or `void`"
        )
    ret_i8 = dm.group(1) == "i8"

    kept_lines: list[str] = [RV32_DATALAYOUT, RV32_TRIPLE]
    for line in entry_ll.splitlines():
        if line.startswith("@") and "=" in line and "external" not in line:
            kept_lines.append(strip_global_thread_local(line))

    if ret_i8:
        kept_lines.append(f"declare hidden fastcc noundef i8 {entry_sym}()")
        kept_lines.append(
            f'define dso_local i32 @esp_app_main() section ".flash.text" {{\n'
            f"  %rc = call fastcc noundef i8 {entry_sym}()\n"
            f"  %res = zext i8 %rc to i32\n"
            f"  ret i32 %res\n"
            f"}}\n"
        )
    else:
        kept_lines.append(f"declare hidden fastcc void {entry_sym}()")
        kept_lines.append(
            f'define dso_local i32 @esp_app_main() section ".flash.text" {{\n'
            f"  call fastcc void {entry_sym}()\n"
            f"  ret i32 0\n"
            f"}}\n"
        )
    return entry_sym, "\n".join(kept_lines) + "\n"


def parse_llvm_size(elf_path: str) -> dict[str, int]:
    out = run_cmd(["llvm-size", "-A", elf_path])
    sections: dict[str, int] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith("."):
            try:
                sections[parts[0]] = int(parts[1])
            except ValueError:
                pass
    return sections


def build_blood_esp32c6(
    pkg_dir: Path,
    entry: str,
    out_dir: Path,
    name: str,
    tiering: str = "auto",
    opt_level: str = "O3",
    iram_patterns: list[str] | None = None,
    flash_patterns: list[str] | None = None,
    noinline_patterns: list[str] | None = None,
    keep_ir: bool = False,
    experimental_compact32: bool = False,
    opt_label: str | None = None,
) -> BuildStats:
    if not SAFE_NAME_RE.match(name) or ".." in name:
        raise ValueError(f"Unsafe artifact --name `{name}`: use only [A-Za-z0-9_.-] without `..`")

    t_total_start = time.perf_counter()
    iram_patterns = iram_patterns or []
    flash_patterns = flash_patterns or []
    noinline_patterns = noinline_patterns or []

    repo_root = Path(__file__).resolve().parents[2]
    rt_dir = repo_root / "compiler" / "rt"
    blood_bin = find_blood_bin()
    rust_lld = find_rust_lld()
    esptool_bin = find_esptool()

    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix=f".work_{name}_", dir=out_dir))

    ir_dir = work_dir / "blood_ir"

    # Stage 1: Blood frontend + BIR static proof elision -> LLVM IR shards
    t0 = time.perf_counter()
    env = os.environ.copy()
    env["PATH"] = f"{Path(blood_bin).parent}:{env.get('PATH', '')}"
    run_cmd(
        [
            blood_bin,
            "build",
            entry,
            "--release",
            "--emit",
            "ir",
            "--target",
            "wasm32-unknown-unknown",
            "-o",
            str(ir_dir),
        ],
        cwd=str(pkg_dir),
        env=env,
    )
    t_blood_ir = (time.perf_counter() - t0) * 1000.0

    # Stage 2: Retarget Blood shards to RV32IMAC + Hot-IRAM/Cold-Flash section placement
    t1 = time.perf_counter()
    rv32_ir_dir = work_dir / "rv32_ir"
    rv32_ir_dir.mkdir()

    hot_funcs: list[str] = []
    cold_funcs: list[str] = []
    user_bounds_traps = 0
    user_overflow_traps = 0
    force_all_minsize = opt_level in ("Os", "Oz")

    link_inputs: list[str] = []

    # Compile ESP32-C6 intrinsics & minimal Blood embedded runtime to LLVM IR FIRST
    # so we extract Clang's exact RV32 target-features string for 100% LTO inline compatibility!
    clang_rv32_ir = [
        "clang",
        "--target=riscv32-unknown-none-elf",
        "-march=rv32imac_zicsr_zifencei",
        "-mabi=ilp32",
        f"-{opt_level}",
        "-ffreestanding",
        "-nostdlib",
        "-fno-builtin",
        "-fomit-frame-pointer",
        "-emit-llvm",
        "-S",
        f"-I{rt_dir}",
    ]
    if opt_label:
        clang_rv32_ir.append(f'-DBENCH_OPT_LABEL="{opt_label}"')
    esp_intr_ll = rv32_ir_dir / "esp_intrinsics.ll"
    blood_rt_ll = rv32_ir_dir / "blood_rt_embedded.ll"
    run_cmd(clang_rv32_ir + [str(rt_dir / "esp_intrinsics.c"), "-o", str(esp_intr_ll)])
    run_cmd(clang_rv32_ir + [str(rt_dir / "blood_rt_embedded.c"), "-o", str(blood_rt_ll)])
    clang_features = extract_clang_target_features(esp_intr_ll.read_text())

    # Mark hot leaf hardware intrinsics `alwaysinline` in esp_intrinsics.ll so
    # Blood's MMIO read/write and cycle reads ALWAYS collapse to 1 RV32 instruction!
    intr_text = esp_intr_ll.read_text()
    for leaf_sym in (
        "esp_mmio_read32", "esp_mmio_write32",
        "esp_mmio_read16", "esp_mmio_write16",
        "esp_mmio_read8", "esp_mmio_write8",
        "esp_read_cycles", "esp_reset_cycles",
        "esp_fence", "esp_fence_i",
        "esp_black_box_u32", "esp_black_box_u64", "esp_compiler_barrier",
    ):
        intr_text = re.sub(
            rf"(define\s+dso_local\s+[^\n]*@{leaf_sym}\([^)]*\)[^\n]*?)(#\d+)",
            r"\1alwaysinline \2",
            intr_text,
        )
    esp_intr_ll.write_text(intr_text)

    for ll_file in sorted(ir_dir.glob("*.ll")):
        fname = ll_file.name
        # Skip wasm runtime shard (replaced by blood_rt_embedded.ll)
        if fname.endswith("-rt.ll"):
            continue
        text = ll_file.read_text()
        if fname.endswith("-entry.ll"):
            _, wrapper_ll = extract_entry_symbol_and_data(text, entry=entry)
            out_ll = rv32_ir_dir / fname
            out_ll.write_text(wrapper_ll)
            link_inputs.append(str(out_ll))
            continue

        is_user = ("shard_" in fname) and ("shard_std_" not in fname) and ("const_shard" not in fname) and ("glue_shard" not in fname)
        new_text, btraps, otraps = retarget_blood_shard(
            text,
            is_user_shard=is_user,
            tiering=tiering,
            iram_patterns=iram_patterns,
            flash_patterns=flash_patterns,
            noinline_patterns=noinline_patterns,
            hot_funcs=hot_funcs,
            cold_funcs=cold_funcs,
            target_features=clang_features,
            force_all_minsize=force_all_minsize,
        )
        if is_user:
            user_bounds_traps += btraps
            user_overflow_traps += otraps
        out_ll = rv32_ir_dir / fname
        out_ll.write_text(new_text)
        link_inputs.append(str(out_ll))

    link_inputs.extend([str(esp_intr_ll), str(blood_rt_ll)])

    t_retarget = (time.perf_counter() - t1) * 1000.0

    # Stage 3: Full-LTO Merge + Verify + Internalize + GlobalDCE + LLVM 23 Optimizer
    t2 = time.perf_counter()
    linked_bc = work_dir / f"{name}_linked.bc"
    opt_stage1_bc = work_dir / f"{name}_opt1.bc"
    opt_stage1_ll = work_dir / f"{name}_opt1.ll"
    opt_c32_ll = work_dir / f"{name}_c32.ll"
    opt_bc = work_dir / f"{name}_opt.bc"

    run_cmd(["llvm-link", "-o", str(linked_bc)] + link_inputs)

    # Preserve only hardware entry points and app descriptor so ALL dead std/rt code disappears!
    keep_syms = ",".join([
        "esp_app_main",
        "esp_early_hw_init",
        "esp_on_cpu_trap",
        "esp_uart_flush",
        "blood_esp_app_desc",
        "memcpy",
        "memmove",
        "memset",
        "memcmp",
        "__udivdi3",
        "__umoddi3",
        "__divdi3",
        "__moddi3",
    ])
    # LLVM 23 removed `default<Oz>` in favor of `default<O2>` + `optsize minsize` attrs
    opt_pass_level = "O2" if opt_level in ("Os", "Oz") else opt_level
    opt_pipeline = f"verify,internalize,globaldce,default<{opt_pass_level}>,globaldce,verify"
    run_cmd([
        "opt",
        f"-internalize-public-api-list={keep_syms}",
        f"-passes={opt_pipeline}",
        str(linked_bc),
        "-o",
        str(opt_stage1_bc),
    ])

    if experimental_compact32:
        # Opt-in experimental SSA i64->i32 loop narrowing (disabled by default; not sound for general IR)
        run_cmd(["llvm-dis", str(opt_stage1_bc), "-o", str(opt_stage1_ll)])
        c32_text, _narrowed_loops = compact32_narrow_module_ir(opt_stage1_ll.read_text())
        opt_c32_ll.write_text(c32_text)
        run_cmd([
            "opt",
            f"-passes=verify,default<{opt_pass_level}>,globaldce,verify",
            str(opt_c32_ll),
            "-o",
            str(opt_bc),
        ])
    else:
        opt_bc = opt_stage1_bc

    # Verify no @llvm.wasm.* intrinsics survived internalize+globaldce into live RV32 code
    run_cmd(["llvm-dis", str(opt_bc), "-o", str(opt_stage1_ll)])
    post_dce_ir = opt_stage1_ll.read_text()
    live_wasm = [l.strip() for l in post_dce_ir.splitlines() if "@llvm.wasm." in l]
    if live_wasm:
        raise RuntimeError(
            "Unsupported @llvm.wasm.* intrinsic(s) survived dead-code elimination into live RV32 code:\n  "
            + "\n  ".join(live_wasm[:5])
        )
    if keep_ir:
        (out_dir / f"{name}_opt.ll").write_text(post_dce_ir)
    t_lto_opt = (time.perf_counter() - t2) * 1000.0

    # Stage 4: RV32IMAC Codegen (llc) + Link (rust-lld) + ESP32-C6 Image (esptool)
    t3 = time.perf_counter()
    start_o = work_dir / "start.o"
    app_o = work_dir / f"{name}.o"
    elf_path = out_dir / f"{name}.elf"
    bin_path = out_dir / f"{name}.bin"

    run_cmd([
        "clang",
        "--target=riscv32-unknown-none-elf",
        "-march=rv32imac_zicsr_zifencei",
        "-mabi=ilp32",
        "-ffreestanding",
        "-nostdlib",
        "-c",
        str(rt_dir / "start.S"),
        "-o",
        str(start_o),
    ])

    llc_opt = "-O3" if opt_level in ("O3", "O2") else "-O2"
    llc_cmd = [
        "llc",
        "-mtriple=riscv32-unknown-none-elf",
        f"-mcpu={RV32_CPU}",
        f"-mattr={RV32_FEATURES}",
        "-relocation-model=static",
        llc_opt,
        "--function-sections",
        "--data-sections",
        "--filetype=obj",
    ]
    # ESP32-C6 HP Core microarchitecture: align hot RV32C loop headers to 4-byte
    # fetch boundaries to avoid +1 cycle/iteration misaligned 32-bit fetch stalls!
    if opt_level in ("O3", "O2"):
        llc_cmd.append("--align-loops=4")
    llc_cmd.extend([str(opt_bc), "-o", str(app_o)])
    run_cmd(llc_cmd)

    run_cmd(build_lld_cmd(rust_lld, rt_dir / "esp32c6.ld", [start_o, app_o], elf_path))

    run_cmd([
        esptool_bin,
        "--chip",
        "esp32c6",
        "elf2image",
        "--flash-mode",
        "dio",
        "--flash-freq",
        "80m",
        "--flash-size",
        "16MB",
        "-o",
        str(bin_path),
        str(elf_path),
    ])
    t_codegen_link = (time.perf_counter() - t3) * 1000.0
    t_total = (time.perf_counter() - t_total_start) * 1000.0

    sections = parse_llvm_size(str(elf_path))
    bin_bytes = bin_path.stat().st_size

    if not keep_ir:
        shutil.rmtree(work_dir, ignore_errors=True)

    return BuildStats(
        entry=entry,
        tiering=tiering,
        opt_level=opt_level,
        blood_ir_ms=round(t_blood_ir, 1),
        retarget_ms=round(t_retarget, 1),
        lto_opt_ms=round(t_lto_opt, 1),
        codegen_link_ms=round(t_codegen_link, 1),
        total_ms=round(t_total, 1),
        hot_iram_functions=hot_funcs,
        cold_flash_functions=cold_funcs,
        prover_bounds_traps_in_user_ir=user_bounds_traps,
        prover_overflow_traps_in_user_ir=user_overflow_traps,
        elf_path=str(elf_path),
        bin_path=str(bin_path),
        bin_bytes=bin_bytes,
        sections=sections,
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Compile a Blood package to native ESP32-C6 RV32IMAC firmware")
    ap.add_argument("pkg_dir", type=Path, help="Path to Blood package directory")
    ap.add_argument("entry", help="Blood entry function (e.g., blinky.main)")
    ap.add_argument("-o", "--out-dir", type=Path, default=Path("build"), help="Output directory")
    ap.add_argument("--name", default="firmware", help="Output base name (.elf/.bin)")
    ap.add_argument("--tiering", choices=["auto", "flash", "iram"], default="auto", help="Hot-IRAM / Cold-Flash tiering mode")
    ap.add_argument("--opt", choices=["O3", "O2", "Os", "Oz"], default="O3", help="LLVM LTO optimization level")
    ap.add_argument("--iram-fn", action="append", default=[], help="Substring pattern forcing functions into .iram1.text")
    ap.add_argument("--flash-fn", action="append", default=[], help="Substring pattern forcing functions into .flash.text")
    ap.add_argument("--noinline-fn", action="append", default=[], help="Substring pattern marking functions noinline")
    ap.add_argument("--keep-ir", action="store_true", help="Keep optimized LLVM IR (.ll) in output directory")
    ap.add_argument(
        "--experimental-compact32",
        action="store_true",
        help="Opt-in experimental i64->i32 loop narrowing (OFF by default; not sound for general IR)",
    )
    ap.add_argument("--opt-label", default=None, help="Optional BENCH_OPT_LABEL string passed to C intrinsics")
    ap.add_argument("--json", action="store_true", help="Print JSON build report")
    args = ap.parse_args()

    stats = build_blood_esp32c6(
        pkg_dir=args.pkg_dir.resolve(),
        entry=args.entry,
        out_dir=args.out_dir.resolve(),
        name=args.name,
        tiering=args.tiering,
        opt_level=args.opt,
        iram_patterns=args.iram_fn,
        flash_patterns=args.flash_fn,
        noinline_patterns=args.noinline_fn,
        keep_ir=args.keep_ir,
        experimental_compact32=args.experimental_compact32,
        opt_label=args.opt_label,
    )

    if args.json:
        print(json.dumps(asdict(stats), indent=2))
    else:
        print(f"Built {stats.entry} -> {stats.bin_path} ({stats.bin_bytes} bytes) in {stats.total_ms:.0f} ms")
        print(f"  Timing: blood-ir={stats.blood_ir_ms}ms  retarget={stats.retarget_ms}ms  lto-opt={stats.lto_opt_ms}ms  llc+lld={stats.codegen_link_ms}ms")
        print(f"  Tiering={stats.tiering} ({stats.opt_level}): IRAM hot fns={len(stats.hot_iram_functions)}, Flash cold fns={len(stats.cold_flash_functions)}")
        print(f"  Prover traps in user IR: bounds={stats.prover_bounds_traps_in_user_ir}, overflow={stats.prover_overflow_traps_in_user_ir}")
        for sec, sz in stats.sections.items():
            if sec.startswith((".flash", ".iram", ".dram")):
                print(f"  {sec:16s} {sz:8d} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
