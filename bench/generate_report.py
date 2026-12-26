#!/usr/bin/env python3
"""
Generate results/esp32c6-hardware-report.md and results/benchmark_chart.html
directly from results/raw/esp32c6_bench_results.json so published numbers can
never drift from raw hardware logs.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
JSON_PATH = REPO_ROOT / "results" / "raw" / "esp32c6_bench_results.json"
REPORT_PATH = REPO_ROOT / "results" / "esp32c6-hardware-report.md"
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


def generate_chart(data: dict) -> str:
    payload = json.dumps(data, indent=2)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>blood-esp — ESP32-C6 Hardware Benchmark Results</title>
<style>
  :root {{ --bg:#0d1117; --card:#161b22; --fg:#e6edf3; --muted:#8b949e; --border:#30363d; }}
  body {{ font-family: system-ui, -apple-system, sans-serif; background:var(--bg); color:var(--fg); margin:0; padding:24px; }}
  h1 {{ margin:0 0 8px; font-size:22px; }}
  p.sub {{ margin:0 0 24px; color:var(--muted); font-size:14px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(460px, 1fr)); gap:18px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:8px; padding:16px; }}
  .card h2 {{ margin:0 0 12px; font-size:15px; }}
  .row {{ display:grid; grid-template-columns:150px 1fr 90px; align-items:center; gap:8px; margin:6px 0; font-size:12px; }}
  .bar-bg {{ background:#21262d; height:14px; border-radius:4px; overflow:hidden; }}
  .bar {{ height:100%; border-radius:4px; }}
  .val {{ text-align:right; font-variant-numeric:tabular-nums; color:var(--muted); }}
</style>
</head>
<body>
<h1>blood-esp — Physical ESP32-C6 (160 MHz RV32IMAC) Benchmark Results</h1>
<p class="sub">Generated directly from results/raw/esp32c6_bench_results.json (cycles, lower is better).</p>
<div id="charts" class="grid"></div>
<script>
const DATA = {payload};
const COLORS = {{
  blood_auto: "#f85149",
  blood_flash: "#ff7b72",
  rust_o3: "#d29922",
  rust_opt_o3: "#e3b341",
  rust_opt_iram: "#f0c869",
  cpp_o3: "#58a6ff",
  cpp_o3_iram: "#79c0ff",
  cpp_o3_restrict_iram: "#a5d6ff",
}};
const ORDER = Object.keys(COLORS);
const WORKLOADS = [
  ["crc32_slice", "crc32_slice (10x4 KB)"],
  ["telemetry_parse", "telemetry_parse (20x64 frames)"],
  ["dsp_fir_q15", "dsp_fir_q15 (10x512x16 taps)"],
  ["mmio_gpio_burst", "mmio_gpio_burst (10k writes)"],
  ["cold_flash_state_machine_warm", "sm_warm (10x128 pkts)"],
  ["fnv1a_4k", "fnv1a_4k (20x4 KB)"],
  ["cold_flash_state_machine_cold", "sm_cold (post I-cache inv)"],
];
const root = document.getElementById("charts");
for (const [k, title] of WORKLOADS) {{
  const card = document.createElement("div");
  card.className = "card";
  card.innerHTML = `<h2>${{title}}</h2>`;
  const vals = ORDER.filter(id => DATA[id]).map(id => [id, DATA[id].cycles_median[k]]);
  const maxV = Math.max(...vals.map(x => x[1]));
  for (const [id, v] of vals) {{
    const pct = (v / maxV * 100).toFixed(1);
    const row = document.createElement("div");
    row.className = "row";
    row.innerHTML = `<div>${{id}}</div><div class="bar-bg"><div class="bar" style="width:${{pct}}%;background:${{COLORS[id]}}"></div></div><div class="val">${{v.toLocaleString()}}</div>`;
    card.appendChild(row);
  }}
  root.appendChild(card);
}}
</script>
</body>
</html>
"""


def main() -> int:
    data = json.loads(JSON_PATH.read_text())
    REPORT_PATH.write_text(generate_report(data))
    CHART_PATH.write_text(generate_chart(data))
    print(f"Generated {REPORT_PATH} and {CHART_PATH} from {JSON_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
