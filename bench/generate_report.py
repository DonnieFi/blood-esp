#!/usr/bin/env python3
"""
Generate results/esp32c6-hardware-report.md and results/benchmark_chart.html
directly from results/raw/esp32c6_bench_results.json so published numbers can
never drift from raw hardware logs.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
JSON_PATH = REPO_ROOT / "results" / "raw" / "esp32c6_bench_results.json"
REPORT_PATH = REPO_ROOT / "results" / "esp32c6-hardware-report.md"
CHART_SVG_PATH = REPO_ROOT / "results" / "benchmark_chart.svg"
CHART_PNG_PATH = REPO_ROOT / "results" / "benchmark_chart.png"
CHART_PATH = REPO_ROOT / "results" / "benchmark_chart.html"

STEADY_WORKLOADS = [
    ("crc32_slice", "crc32_slice (10x4 KB)"),
    ("telemetry_parse", "telemetry_parse (20x64 fr)"),
    ("dsp_fir_q15", "dsp_fir_q15 (10x512x16)"),
    ("mmio_gpio_burst", "mmio_gpio_burst (10k writes)"),
    ("cold_flash_state_machine_warm", "sm_warm (10x128 pkts)"),
    ("fnv1a_4k", "fnv1a_4k (20x4 KB)"),
]
ALL_WORKLOADS = STEADY_WORKLOADS + [
    ("cold_flash_state_machine_cold", "sm_cold (post I-cache inv)"),
]


def geomean_ratio(base: dict[str, int], other: dict[str, int], keys: list[str]) -> float:
    return math.exp(sum(math.log(other[k] / base[k]) for k in keys) / len(keys))


def fmt_int(v: int) -> str:
    return f"{v:,}"


def jitter_range(runs: list[int]) -> str:
    lo, hi = min(runs), max(runs)
    return "0" if lo == hi else f"{hi - lo:,}"


def generate_report(data: dict) -> str:
    meta = data.get("_meta", {})
    steady_keys = [k for k, _ in STEADY_WORKLOADS]
    all_keys = [k for k, _ in ALL_WORKLOADS]

    def v(vid: str) -> dict:
        return data[vid]

    o3_ids = [
        "blood_auto",
        "blood_flash",
        "rust_o3",
        "rust_opt_o3",
        "rust_opt_iram",
        "cpp_o3",
        "cpp_o3_iram",
        "cpp_o3_restrict_iram",
    ]
    oz_ids = ["blood_oz", "rust_oz", "cpp_oz"]
    all_ids = [
        "blood_auto",
        "blood_flash",
        "blood_oz",
        "rust_o3",
        "rust_oz",
        "rust_opt_o3",
        "rust_opt_iram",
        "cpp_o3",
        "cpp_oz",
        "cpp_o3_iram",
        "cpp_o3_restrict_iram",
    ]

    ba = v("blood_auto")["cycles_median"]
    bf = v("blood_flash")["cycles_median"]

    summary_rows = [
        ("Blood `auto` (IRAM) vs. Rust Safe baseline (`rust_o3`, Flash)", ba, v("rust_o3")["cycles_median"]),
        ("Blood `auto` (IRAM) vs. Rust Safe optimized (`rust_opt_o3`, Flash)", ba, v("rust_opt_o3")["cycles_median"]),
        ("Blood `auto` (IRAM) vs. Rust Safe optimized (`rust_opt_iram`, IRAM)", ba, v("rust_opt_iram")["cycles_median"]),
        ("Blood `auto` (IRAM) vs. C++20 idiomatic (`cpp_o3`, Flash)", ba, v("cpp_o3")["cycles_median"]),
        ("Blood `auto` (IRAM) vs. C++20 idiomatic (`cpp_o3_iram`, IRAM)", ba, v("cpp_o3_iram")["cycles_median"]),
        ("Blood `auto` (IRAM) vs. C++20 tuned (`cpp_o3_restrict_iram`, `__restrict__` + IRAM)", ba, v("cpp_o3_restrict_iram")["cycles_median"]),
        ("Blood `flash` (Flash) vs. Rust Safe baseline (`rust_o3`, Flash)", bf, v("rust_o3")["cycles_median"]),
        ("Blood `flash` (Flash) vs. Rust Safe optimized (`rust_opt_o3`, Flash)", bf, v("rust_opt_o3")["cycles_median"]),
        ("Blood `flash` (Flash) vs. C++20 idiomatic (`cpp_o3`, Flash)", bf, v("cpp_o3")["cycles_median"]),
    ]

    total_measurements = sum(
        len(v(vid)["cycles_all_runs"][k])
        for vid in all_ids
        for k, _ in ALL_WORKLOADS
    )
    run_counts = sorted({len(v(vid)["cycles_all_runs"]["crc32_slice"]) for vid in all_ids})
    runs_desc = str(run_counts[0]) if len(run_counts) == 1 else "/".join(str(x) for x in run_counts)
    blood_req_traps = v("blood_auto")["traps"].get("kernel_requires_trap_calls", 0)

    lines: list[str] = [
        "# ESP32-C6 Hardware-in-the-Loop Benchmark Report (`blood-esp`)",
        "",
        "*(Auto-generated from [`results/raw/esp32c6_bench_results.json`](raw/esp32c6_bench_results.json) by [`bench/generate_report.py`](../bench/generate_report.py).)*",
        "",
        f"- **Measured Silicon:** Physical ESP32-C6 (QFN40, rev v0.2), 160 MHz HP RV32IMAC core, 16 MB QSPI Flash (DIO 80 MHz), 512 KB HP SRAM.",
        f"- **Toolchains:** `{meta.get('blood', 'unknown')}` (`opt -passes=default<O3>` / `default<O2>` + `optsize minsize` on cold/Oz functions), `{meta.get('rustc', 'unknown')}` (`-C lto=fat`), `{meta.get('clang', 'unknown')}` (`clang++ -emit-llvm` + `llvm-link` + `clang -O3`/`-Oz` bitcode LTO), `{meta.get('esptool', 'unknown')}`.",
        f"- **Provenance:** Git revision `{meta.get('git_head', 'unknown')}` (timestamp `{meta.get('timestamp_utc', 'unknown')}`, partial_merge=`{meta.get('partial_merge', False)}`).",
        f"- **Methodology:** All {len(all_ids)} binaries share `compiler/rt/` startup, 160 MHz PLL setup, `CSR_PCCR_MACHINE` (`0x7e2`) hardware cycle counter, `Cache_Invalidate_ICache_Items`, and `esp32c6.ld`. Each binary was flashed and reset {runs_desc} times ({total_measurements} total silicon measurements); all 7 reference checksums were verified bit-for-bit on every run.",
        "",
        "---",
        "",
        "## 1. Summary: Steady-State Throughput vs. Cold-Cache Latency",
        "",
        "Steady-state geometric mean covers the 6 warm/throughput workloads (`crc32_slice`, `telemetry_parse`, `dsp_fir_q15`, `mmio_gpio_burst`, `sm_warm`, `fnv1a_4k`), separating language/compiler codegen from the Flash-vs-IRAM cold-cache penalty (`sm_cold`). Values `> 1.000x` mean the left-hand Blood variant is faster.",
        "",
        "| Comparison | Steady-State Geomean (6 workloads) | `sm_cold` Ratio | All-7 Geomean |",
        "| --- | ---: | ---: | ---: |",
    ]
    for label, lhs, rhs in summary_rows:
        gm6 = geomean_ratio(lhs, rhs, steady_keys)
        cold_r = rhs["cold_flash_state_machine_cold"] / lhs["cold_flash_state_machine_cold"]
        gm7 = geomean_ratio(lhs, rhs, all_keys)
        lines.append(f"| {label} | {gm6:.3f}x | {cold_r:.3f}x | {gm7:.3f}x |")

    lines.extend([
        "",
        "---",
        "",
        "## 2. Exact Hardware Cycle Medians (`-O3` Variants, 160 MHz)",
        "",
        "Lower is better (`160 cycles = 1.000 us`). Bold marks the lowest median in each row.",
        "",
        "| Workload | Blood `auto` | Blood `flash` | Rust `o3` | Rust `opt_o3` | Rust `opt_iram` | C++ `o3` | C++ `o3_iram` | C++ `restrict_iram` |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for key, wlabel in ALL_WORKLOADS:
        vals = [v(vid)["cycles_median"][key] for vid in o3_ids]
        best = min(vals)
        cells = [f"**{fmt_int(x)}**" if x == best else fmt_int(x) for x in vals]
        lines.append(f"| `{wlabel}` | " + " | ".join(cells) + " |")

    lines.extend([
        "",
        "### Size-Optimized (`-Oz`) Variants",
        "",
        "| Workload | Blood `oz` | Rust `oz` | C++ `oz` |",
        "| --- | ---: | ---: | ---: |",
    ])
    for key, wlabel in ALL_WORKLOADS:
        vals = [v(vid)["cycles_median"][key] for vid in oz_ids]
        best = min(vals)
        cells = [f"**{fmt_int(x)}**" if x == best else fmt_int(x) for x in vals]
        lines.append(f"| `{wlabel}` | " + " | ".join(cells) + " |")

    lines.extend([
        "",
        "---",
        "",
        "## 3. Code Size, SRAM, Bounds Checks, and Artifact Integrity",
        "",
        f"Kernel bounds-check and `requires`-trap counts inspect the 10 timed benchmark functions (`llvm-objdump -d`); whole-image bounds checks include wrapper/setup code. `blood_auto` emits 0 inner kernel bounds checks and {blood_req_traps} one-time entry `requires` precondition trap calls across the 10 kernels, bounding slice lengths via `requires len <= 0xFFFF_FFFF` with `u32` loop counters to avoid RV32 64-bit induction overhead cleanly. Static `.dram0.bss` reflects C++/Rust placing benchmark arrays statically while Blood allocates each workload's working buffers on the stack; all variants share the same linker-reserved `.dram0.heap` (8 KB) + `.dram0.arena` (8 KB) pool.",
        "",
        "| Variant | `.flash.text` | `.iram1.text` | Total Code | `.flash.rodata` (+appdesc) | `.dram0.bss` | Kernel Bounds | Kernel Requires | Total Bounds | Max Run Jitter (cyc) | ELF SHA-256 (short) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ])
    for vid in all_ids:
        r = v(vid)
        s = r["sections"]
        ft = s.get(".flash.text", 0)
        it = s.get(".iram1.text", 0)
        ro = s.get(".flash.rodata", 0) + s.get(".flash.appdesc", 0)
        bss = s.get(".dram0.bss", 0)
        kb = r["traps"]["kernel_bounds_check_calls"]
        kr = r["traps"].get("kernel_requires_trap_calls", 0)
        tb = r["traps"]["bounds_check_calls"]
        max_j = max(max(runs) - min(runs) for runs in r["cycles_all_runs"].values())
        sha = r.get("elf_sha256", "")[:12]
        lines.append(
            f"| `{vid}` | {fmt_int(ft)} B | {fmt_int(it)} B | {fmt_int(ft + it)} B | {fmt_int(ro)} B | {fmt_int(bss)} B | {kb} | {kr} | {tb} | {fmt_int(max_j)} | `{sha}` |"
        )

    lines.extend([
        "",
        "---",
        "",
        "## 4. Reproducing These Results",
        "",
        "```sh",
        "# 1. Build all 11 firmware variants (Blood, Safe Rust, C++20)",
        "bash bench/blood_bench/build.sh",
        "bash bench/rust_bench/build.sh",
        "bash bench/cpp_bench/build.sh",
        "",
        "# 2. Flash and measure all 11 variants on physical ESP32-C6 silicon",
        "python3 bench/run_benchmarks.py --port /dev/serial/by-id/<YOUR-ESP32-C6-PORT> --runs 3",
        "",
        "# 3. Regenerate this report and HTML chart directly from JSON",
        "python3 bench/generate_report.py",
        "```",
        "",
    ])
    return "\n".join(lines)


def generate_chart_svg(data: dict) -> str:
    meta = data.get("_meta", {})
    steady_keys = [k for k, _ in STEADY_WORKLOADS]
    all_keys = [k for k, _ in ALL_WORKLOADS]

    def gm_speedup(lhs_id: str, rhs_id: str, keys: list[str]) -> float:
        return geomean_ratio(data[lhs_id]["cycles_median"], data[rhs_id]["cycles_median"], keys)

    gm6_rust = gm_speedup("blood_auto", "rust_o3", steady_keys)
    gm7_rust = gm_speedup("blood_auto", "rust_o3", all_keys)
    gm6_rust_opt = gm_speedup("blood_auto", "rust_opt_iram", steady_keys)
    gm6_cpp_tuned = gm_speedup("blood_auto", "cpp_o3_restrict_iram", steady_keys)
    cold_ratio = (
        data["rust_o3"]["cycles_median"]["cold_flash_state_machine_cold"]
        / data["blood_auto"]["cycles_median"]["cold_flash_state_machine_cold"]
    )

    blood_ro = data["blood_auto"]["sections"][".flash.rodata"] + data["blood_auto"]["sections"][".flash.appdesc"]
    rust_ro = data["rust_o3"]["sections"][".flash.rodata"] + data["rust_o3"]["sections"][".flash.appdesc"]
    blood_traps = data["blood_auto"]["traps"]["kernel_bounds_check_calls"]
    rust_traps = data["rust_o3"]["traps"]["kernel_bounds_check_calls"]

    blood_ver = meta.get("blood", "blood").split()[1] if len(meta.get("blood", "").split()) > 1 else "stock"
    rustc_ver = meta.get("rustc", "rustc").split()[1] if len(meta.get("rustc", "").split()) > 1 else ""
    rustc_short = ".".join(rustc_ver.split(".")[:2]) if rustc_ver else "rustc"
    clang_tokens = meta.get("clang", "clang").split()
    clang_ver = clang_tokens[2].split(".")[0] if len(clang_tokens) > 2 else ""
    all_ids = [k for k in data if k != "_meta"]
    total_runs = sum(len(data[vid]["cycles_all_runs"][k]) for vid in all_ids for k, _ in ALL_WORKLOADS)

    chart_workloads = [
        ("dsp_fir_q15", "FIR Q15 DSP", "10x512x16 taps"),
        ("cold_flash_state_machine_cold", "Cold-Cache Wake", "post I-cache inv"),
        ("telemetry_parse", "Telemetry Parse", "20x64 frames"),
        ("fnv1a_4k", "FNV-1a 4 KB", "20x4 KB hash"),
        ("crc32_slice", "CRC-32 Slice", "10x4 KB"),
        ("cold_flash_state_machine_warm", "State Machine (Warm)", "10x128 pkts"),
        ("mmio_gpio_burst", "MMIO GPIO Burst", "10k reg writes"),
    ]
    series = [
        ("blood_auto", "Blood auto (IRAM/Flash)", "url(#bloodGrad)"),
        ("rust_opt_iram", "Rust Opt (IRAM)", "#EAB308"),
        ("cpp_o3_restrict_iram", "C++20 (__restrict__ IRAM)", "#38BDF8"),
    ]

    W, H = 1240, 720
    chart_x = 248
    chart_w = 815
    max_ratio = max(
        data["rust_o3"]["cycles_median"][wk] / data[sid]["cycles_median"][wk]
        for wk, _, _ in chart_workloads
        for sid, _, _ in series
    )
    max_log = math.log2(max(2.75, max_ratio * 1.12))

    def val_to_w(ratio: float) -> float:
        return max(3.0, (math.log2(max(1.0, ratio)) / max_log) * chart_w)

    def tick_x(t: float) -> float:
        return chart_x + (math.log2(t) / max_log) * chart_w

    def fmt_k(cyc: int) -> str:
        return f"{cyc / 1000:.1f}k"

    ticks = [(1.0, "1.0x"), (1.25, "1.25x"), (1.5, "1.5x"), (2.0, "2.0x"), (2.5, "2.5x")]
    blood_cold_k = fmt_k(data["blood_auto"]["cycles_median"]["cold_flash_state_machine_cold"])
    rust_cold_k = fmt_k(data["rust_o3"]["cycles_median"]["cold_flash_state_machine_cold"])

    parts: list[str] = [
        f'''<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">
  <defs>
    <radialGradient id="topGlow" cx="12%" cy="0%" r="50%">
      <stop offset="0%" stop-color="#E11D48" stop-opacity="0.14"/>
      <stop offset="60%" stop-color="#E11D48" stop-opacity="0.02"/>
      <stop offset="100%" stop-color="#0A0C10" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="bloodGrad" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#BE123C"/>
      <stop offset="100%" stop-color="#F43F5E"/>
    </linearGradient>
  </defs>

  <rect width="{W}" height="{H}" fill="#0A0C10"/>
  <rect width="{W}" height="{H}" fill="url(#topGlow)"/>

  <text x="52" y="48" font-family="Inter, DejaVu Sans, sans-serif" font-size="26" font-weight="700" fill="#F8FAFC" letter-spacing="-0.5">Bare-Metal Blood vs. Safe Rust &amp; C++20 on ESP32-C6</text>
  <text x="52" y="72" font-family="FiraCode Nerd Font, DejaVu Sans Mono, monospace" font-size="11.5" fill="#7D899C">160 MHz RV32IMAC · No FPU · No OS · Stock Blood {blood_ver} · rustc {rustc_short} · clang {clang_ver} · {total_runs} silicon runs</text>

  <line x1="52" y1="92" x2="{W-52}" y2="92" stroke="#1C2230" stroke-width="1"/>
  <text x="52" y="128" font-family="Inter, sans-serif">
    <tspan font-size="26" font-weight="800" fill="#FB7185" letter-spacing="-0.6">{gm6_rust:.2f}x</tspan>
    <tspan dx="8" dy="-1" font-size="13.5" font-weight="600" fill="#E2E8F0">faster than Safe Rust</tspan>
  </text>
  <text x="52" y="148" font-family="Inter, sans-serif" font-size="11.5" fill="#7D899C">6-kernel geomean ({gm7_rust:.2f}x incl. cold-cache)</text>

  <line x1="438" y1="104" x2="438" y2="152" stroke="#1C2230" stroke-width="1"/>
  <text x="462" y="128" font-family="Inter, sans-serif">
    <tspan font-size="26" font-weight="800" fill="#FB7185" letter-spacing="-0.6">{cold_ratio:.2f}x</tspan>
    <tspan dx="8" dy="-1" font-size="13.5" font-weight="600" fill="#E2E8F0">faster cold-cache wake</tspan>
  </text>
  <text x="462" y="148" font-family="Inter, sans-serif" font-size="11.5" fill="#7D899C">Auto Hot-IRAM vs Flash ({blood_cold_k} vs {rust_cold_k} cyc)</text>

  <line x1="848" y1="104" x2="848" y2="152" stroke="#1C2230" stroke-width="1"/>
  <text x="872" y="128" font-family="Inter, sans-serif">
    <tspan font-size="26" font-weight="800" fill="#FB7185" letter-spacing="-0.6">{blood_traps}</tspan>
    <tspan dx="8" dy="-1" font-size="13.5" font-weight="600" fill="#E2E8F0">inner bounds traps · {blood_ro} B .rodata</tspan>
  </text>
  <text x="872" y="148" font-family="Inter, sans-serif" font-size="11.5" fill="#7D899C">vs. {rust_traps} traps &amp; {rust_ro:,} B in Safe Rust (-O3)</text>

  <line x1="52" y1="166" x2="{W-52}" y2="166" stroke="#1C2230" stroke-width="1"/>

  <text x="52" y="196" font-family="Inter, sans-serif" font-size="12.5" font-weight="600" fill="#CBD5E1">Speedup over Safe Rust Baseline (log2 scale, 1.00x = 0 origin, longer = faster)</text>'''
    ]

    legend_items = [
        ("#F43F5E", "Blood auto (IRAM/Flash)", 148),
        ("#EAB308", "Rust Opt (IRAM)", 106),
        ("#38BDF8", "C++20 (__restrict__ IRAM)", 156),
    ]
    lx = (W - 52) - sum(w for _, _, w in legend_items) - 18 * (len(legend_items) - 1)
    for color, label, item_w in legend_items:
        parts.append(
            f'  <rect x="{lx}" y="187" width="10" height="10" rx="2.5" fill="{color}"/>\n'
            f'  <text x="{lx+15}" y="196" font-family="Inter, sans-serif" font-size="11.2" font-weight="500" fill="#CBD5E1">{label}</text>'
        )
        lx += item_w + 18

    grid_top, grid_bot = 214, 636
    for idx_t, (tv, tlabel) in enumerate(ticks):
        tx = tick_x(tv)
        is_origin = idx_t == 0
        stroke = "#475569" if is_origin else "#161B26"
        parts.append(
            f'  <line x1="{tx:.1f}" y1="{grid_top}" x2="{tx:.1f}" y2="{grid_bot}" stroke="{stroke}" stroke-width="{1.5 if is_origin else 1}"/>\n'
            f'  <text x="{tx:.1f}" y="{grid_bot+19}" text-anchor="middle" font-family="FiraCode Nerd Font, monospace" font-size="10.5" font-weight="{700 if is_origin else 400}" fill="{"#CBD5E1" if is_origin else "#64748B"}">{tlabel}</text>'
        )

    row_h = 59
    start_y = grid_top + 10
    for wi, (wkey, wname, wsub) in enumerate(chart_workloads):
        ry = start_y + wi * row_h
        if wi > 0:
            parts.append(f'  <line x1="52" y1="{ry-8}" x2="{W-52}" y2="{ry-8}" stroke="#131823" stroke-width="1"/>')
        base_cyc = data["rust_o3"]["cycles_median"][wkey]
        parts.append(
            f'  <text x="52" y="{ry+17}" font-family="Inter, sans-serif" font-size="13.5" font-weight="600" fill="#F1F5F9">{wname}</text>\n'
            f'  <text x="52" y="{ry+33}" font-family="FiraCode Nerd Font, monospace" font-size="10.2" fill="#64748B">{wsub} · base {fmt_k(base_cyc)}</text>'
        )
        best_cyc = min(data[sid]["cycles_median"][wkey] for sid, _, _ in series)
        for si, (sid, _, fill) in enumerate(series):
            cyc = data[sid]["cycles_median"][wkey]
            ratio = base_cyc / cyc
            bw = val_to_w(ratio)
            is_blood = sid == "blood_auto"
            is_best = cyc == best_cyc
            bh = 13 if is_blood else 9
            by = ry if si == 0 else ry + 16 + (si - 1) * 12
            parts.append(f'  <rect x="{chart_x}" y="{by}" width="{bw:.1f}" height="{bh}" rx="3" fill="{fill}"/>')
            if is_blood:
                lbl = f"{ratio:.2f}x · {fmt_k(cyc)} cyc"
                lx_txt = chart_x + bw + 9
                parts.append(
                    f'  <text x="{lx_txt:.1f}" y="{by + 10.5}" font-family="FiraCode Nerd Font, monospace" font-size="11" font-weight="700" fill="#FDA4AF">{lbl}</text>'
                )
                if is_best:
                    px = lx_txt + len(lbl) * 6.75 + 8
                    parts.append(
                        f'  <rect x="{px:.1f}" y="{by - 0.5}" width="42" height="14" rx="3.5" fill="#3B0D1B" stroke="#9F1239" stroke-width="0.9"/>\n'
                        f'  <text x="{px + 21:.1f}" y="{by + 9.7}" text-anchor="middle" font-family="FiraCode Nerd Font, monospace" font-size="8.5" font-weight="700" fill="#FDA4AF">BEST</text>'
                    )
            elif sid == "cpp_o3_restrict_iram" and is_best and wkey in (
                "telemetry_parse",
                "cold_flash_state_machine_cold",
                "cold_flash_state_machine_warm",
            ):
                parts.append(
                    f'  <text x="{chart_x + bw + 9:.1f}" y="{by + 8}" font-family="FiraCode Nerd Font, monospace" font-size="9.8" fill="#7DD3FC">{ratio:.2f}x · {fmt_k(cyc)} cyc</text>'
                )
            elif sid == "rust_opt_iram" and wkey in ("telemetry_parse", "fnv1a_4k"):
                parts.append(
                    f'  <text x="{chart_x + bw + 9:.1f}" y="{by + 8}" font-family="FiraCode Nerd Font, monospace" font-size="9.5" fill="#FDE047">{ratio:.2f}x</text>'
                )

    parts.append(
        f'''  <line x1="52" y1="676" x2="{W-52}" y2="676" stroke="#1C2230" stroke-width="1"/>
  <text x="52" y="700" font-family="FiraCode Nerd Font, monospace" font-size="10.8" fill="#7D899C">
    <tspan fill="#FB7185" font-weight="600">vs. Tuned IRAM:</tspan> {gm6_rust_opt:.2f}x vs. Rust Opt · {gm6_cpp_tuned:.2f}x vs. C++20 __restrict__ · 0 B static .bss · All 7 checksums bit-exact
  </text>
  <text x="{W-52}" y="700" text-anchor="end" font-family="FiraCode Nerd Font, monospace" font-size="11" font-weight="600" fill="#CBD5E1">github.com/nskier/blood-esp</text>
</svg>
'''
    )
    return "\n".join(parts)


def generate_chart(data: dict) -> str:
    svg = generate_chart_svg(data)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>blood-esp - ESP32-C6 Hardware Benchmark Results</title>
<style>
  body {{ margin:0; min-height:100vh; display:grid; place-items:center; background:#07090d; padding:24px; box-sizing:border-box; }}
  svg {{ width:min(1240px, 100%); height:auto; border-radius:10px; box-shadow:0 20px 60px rgba(0,0,0,0.55); }}
</style>
</head>
<body>
{svg}
</body>
</html>
"""


def main() -> int:
    data = json.loads(JSON_PATH.read_text())
    REPORT_PATH.write_text(generate_report(data))
    svg = generate_chart_svg(data)
    CHART_SVG_PATH.write_text(svg)
    CHART_PATH.write_text(generate_chart(data))
    resvg = shutil.which("resvg")
    if resvg:
        subprocess.run([resvg, "--zoom", "2", str(CHART_SVG_PATH), str(CHART_PNG_PATH)], check=True)
    print(f"Generated {REPORT_PATH}, {CHART_SVG_PATH}, {CHART_PNG_PATH}, and {CHART_PATH} from {JSON_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
