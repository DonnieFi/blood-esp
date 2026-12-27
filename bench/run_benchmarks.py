#!/usr/bin/env python3
"""
Reproducible 3-Way ESP32-C6 Hardware-in-the-Loop (HIL) Benchmark Runner

Flashes each compiled firmware variant (Blood, Safe Rust, Optimized Safe Rust,
and C++20) to a physical ESP32-C6 (strictly enforcing `--chip esp32c6` and an
explicit `--port`), captures live 160 MHz CSR_PCCR_MACHINE cycle counts over
UART0 across N hardware resets, validates `BENCH_START`, `CPU_MHZ=160`,
`BENCH_DONE`, expected `lang`/`opt` tags, and all 7 reference checksums
bit-for-bit, records ELF/BIN SHA-256 hashes + compiler versions + `llvm-size`
+ `llvm-objdump` trap call counts, and writes results/raw/esp32c6_bench_results.json.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import select
import shutil
import statistics
import struct
import subprocess
import sys
import termios
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

EXPECTED_CHECKSUMS: dict[str, str] = {
    "crc32_slice": "0x2f245a0a",
    "telemetry_parse": "0x5655da5d",
    "dsp_fir_q15": "0x833d4c83",
    "mmio_gpio_burst": "0x60093718",
    "cold_flash_state_machine_cold": "0x44fdf96a",
    "cold_flash_state_machine_warm": "0x3f3c345e",
    "fnv1a_4k": "0x0bd35dc5",
}

VARIANTS: list[dict[str, str]] = [
    {
        "id": "blood_auto",
        "label": "Blood auto (-O3 IRAM / -Oz Flash)",
        "lang": "blood",
        "expected_opt": "auto",
        "elf": "bench/blood_bench/build/blood_auto.elf",
        "bin": "bench/blood_bench/build/blood_auto.bin",
    },
    {
        "id": "blood_flash",
        "label": "Blood flash (-O3 Flash)",
        "lang": "blood",
        "expected_opt": "flash",
        "elf": "bench/blood_bench/build/blood_flash.elf",
        "bin": "bench/blood_bench/build/blood_flash.bin",
    },
    {
        "id": "blood_oz",
        "label": "Blood Oz (-Oz Flash)",
        "lang": "blood",
        "expected_opt": "oz",
        "elf": "bench/blood_bench/build/blood_oz.elf",
        "bin": "bench/blood_bench/build/blood_oz.bin",
    },
    {
        "id": "rust_o3",
        "label": "Rust Safe baseline (-O3, Flash)",
        "lang": "rust",
        "expected_opt": "O3",
        "elf": "bench/rust_bench/build/rust_o3.elf",
        "bin": "bench/rust_bench/build/rust_o3.bin",
    },
    {
        "id": "rust_oz",
        "label": "Rust Safe baseline (-Oz, Flash)",
        "lang": "rust",
        "expected_opt": "Oz",
        "elf": "bench/rust_bench/build/rust_oz.elf",
        "bin": "bench/rust_bench/build/rust_oz.bin",
    },
    {
        "id": "rust_opt_o3",
        "label": "Rust Safe optimized (-O3, Flash, aligned)",
        "lang": "rust",
        "expected_opt": "O3_opt",
        "elf": "bench/rust_bench/build/rust_opt_o3.elf",
        "bin": "bench/rust_bench/build/rust_opt_o3.bin",
    },
    {
        "id": "rust_opt_iram",
        "label": "Rust Safe optimized (-O3, IRAM, aligned)",
        "lang": "rust",
        "expected_opt": "O3_opt_iram",
        "elf": "bench/rust_bench/build/rust_opt_iram.elf",
        "bin": "bench/rust_bench/build/rust_opt_iram.bin",
    },
    {
        "id": "cpp_o3",
        "label": "C++20 idiomatic (-O3 LTO, Flash)",
        "lang": "cpp20",
        "expected_opt": "O3",
        "elf": "bench/cpp_bench/build/cpp_o3.elf",
        "bin": "bench/cpp_bench/build/cpp_o3.bin",
    },
    {
        "id": "cpp_oz",
        "label": "C++20 idiomatic (-Oz LTO, Flash)",
        "lang": "cpp20",
        "expected_opt": "Oz",
        "elf": "bench/cpp_bench/build/cpp_oz.elf",
        "bin": "bench/cpp_bench/build/cpp_oz.bin",
    },
    {
        "id": "cpp_o3_iram",
        "label": "C++20 idiomatic (-O3 LTO, IRAM)",
        "lang": "cpp20",
        "expected_opt": "O3_iram",
        "elf": "bench/cpp_bench/build/cpp_o3_iram.elf",
        "bin": "bench/cpp_bench/build/cpp_o3_iram.bin",
    },
    {
        "id": "cpp_o3_restrict_iram",
        "label": "C++20 tuned (-O3 LTO, __restrict__, IRAM, aligned)",
        "lang": "cpp20",
        "expected_opt": "O3_restrict_iram",
        "elf": "bench/cpp_bench/build/cpp_o3_restrict_iram.elf",
        "bin": "bench/cpp_bench/build/cpp_o3_restrict_iram.bin",
    },
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def cmd_version(cmd: list[str]) -> str:
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.STDOUT, text=True).strip()
        return out.splitlines()[0] if out else "unknown"
    except Exception:
        return "unknown"


def find_esptool() -> str:
    for cand in (os.environ.get("BLOOD_ESP_ESPTOOL"), shutil.which("esptool"), shutil.which("esptool.py")):
        if cand and os.path.isfile(cand):
            return cand
    raise FileNotFoundError("Could not locate `esptool` or `esptool.py`")


def parse_sections(elf_path: Path) -> dict[str, int]:
    out = subprocess.check_output(["llvm-size", "-A", str(elf_path)], text=True)
    secs: dict[str, int] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith("."):
            try:
                secs[parts[0]] = int(parts[1])
            except ValueError:
                pass
    return secs


KERNEL_NAMES = (
    "crc32_compute",
    "telemetry_parse_frames",
    "dsp_fir_q15_kernel",
    "mmio_gpio_burst_kernel",
    "run_sm_pass",
    "sm_stage1_classify",
    "sm_stage2_cipher",
    "sm_stage3_ecc_route",
    "sm_stage4_compress_mac",
    "fnv1a_compute",
)


def count_bounds_and_trap_calls(elf_path: Path) -> dict[str, int]:
    out = subprocess.check_output(["llvm-objdump", "-d", str(elf_path)], text=True)
    bounds_calls = 0
    kernel_bounds_calls = 0
    requires_calls = 0
    kernel_requires_calls = 0
    panic_calls = 0
    in_kernel = False
    for line in out.splitlines():
        if line.endswith(">:"):
            in_kernel = any(k in line for k in KERNEL_NAMES)
            continue
        if "\tjal" not in line and "\tj\t" not in line:
            continue
        if "panic_bounds_check" in line or "__blood_trap_bounds" in line:
            bounds_calls += 1
            if in_kernel:
                kernel_bounds_calls += 1
        elif "__blood_trap_requires" in line:
            requires_calls += 1
            if in_kernel:
                kernel_requires_calls += 1
        elif "panicking" in line or "__blood_trap_" in line:
            panic_calls += 1
    return {
        "bounds_check_calls": bounds_calls,
        "kernel_bounds_check_calls": kernel_bounds_calls,
        "requires_trap_calls": requires_calls,
        "kernel_requires_trap_calls": kernel_requires_calls,
        "other_panic_calls": panic_calls,
    }


def flash_and_capture(
    bin_path: Path,
    port: str,
    expected_lang: str,
    expected_opt: str,
    runs: int = 3,
) -> tuple[list[dict[str, tuple[int, str]]], list[str]]:
    subprocess.run(
        [
            find_esptool(),
            "--chip",
            "esp32c6",
            "--port",
            port,
            "--baud",
            "921600",
            "--after",
            "hard-reset",
            "write-flash",
            "0x10000",
            str(bin_path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )

    all_runs: list[dict[str, tuple[int, str]]] = []
    raw_logs: list[str] = []

    for run_idx in range(runs):
        fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            attrs = termios.tcgetattr(fd)
            attrs[0] = 0
            attrs[1] = 0
            attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attrs[3] = 0
            attrs[4] = termios.B115200
            attrs[5] = termios.B115200
            termios.tcsetattr(fd, termios.TCSANOW, attrs)

            TIOCMGET, TIOCMSET = 0x5415, 0x5418
            TIOCM_DTR, TIOCM_RTS = 0x002, 0x004

            def set_lines(dtr: bool, rts: bool) -> None:
                bits = struct.unpack("I", fcntl.ioctl(fd, TIOCMGET, struct.pack("I", 0)))[0]
                bits = (bits | TIOCM_DTR) if dtr else (bits & ~TIOCM_DTR)
                bits = (bits | TIOCM_RTS) if rts else (bits & ~TIOCM_RTS)
                fcntl.ioctl(fd, TIOCMSET, struct.pack("I", bits))

            # Clean hardware reset so every run starts from identical power-on state
            set_lines(False, True)
            time.sleep(0.06)
            termios.tcflush(fd, termios.TCIFLUSH)
            set_lines(False, False)

            buf = bytearray()
            deadline = time.time() + 6.0
            while time.time() < deadline:
                r, _, _ = select.select([fd], [], [], 0.1)
                if r:
                    try:
                        chunk = os.read(fd, 4096)
                    except BlockingIOError:
                        continue
                    if chunk:
                        buf.extend(chunk)
                        if b"=== BENCH_DONE ===" in buf:
                            time.sleep(0.05)
                            break
        finally:
            os.close(fd)

        text = buf.decode("utf-8", errors="replace")
        raw_logs.append(text)

        expected_banner = f"=== BENCH_START lang={expected_lang} opt={expected_opt} ==="
        if expected_banner not in text:
            raise RuntimeError(
                f"Missing expected banner `{expected_banner}` in {bin_path.name} run {run_idx + 1}:\n{text}"
            )
        if "CPU_MHZ=160" not in text:
            raise RuntimeError(f"Expected CPU_MHZ=160 in {bin_path.name} run {run_idx + 1}:\n{text}")
        if "=== BENCH_DONE ===" not in text:
            raise RuntimeError(f"Missing === BENCH_DONE === in {bin_path.name} run {run_idx + 1}:\n{text}")

        parsed: dict[str, tuple[int, str]] = {}
        for m in re.finditer(r"BENCH:([a-zA-Z0-9_]+):(\d+):(0x[0-9a-fA-F]{8})", text):
            name, cyc, cs = m.group(1), int(m.group(2)), m.group(3).lower()
            if name in parsed:
                raise RuntimeError(f"Duplicate benchmark entry `{name}` in {bin_path.name} run {run_idx + 1}")
            parsed[name] = (cyc, cs)
        if set(parsed.keys()) != set(EXPECTED_CHECKSUMS.keys()):
            raise RuntimeError(
                f"Incomplete benchmark output from {bin_path.name}: got {sorted(parsed.keys())}\n{text}"
            )
        for name, expected_cs in EXPECTED_CHECKSUMS.items():
            _, got_cs = parsed[name]
            if got_cs != expected_cs:
                raise RuntimeError(
                    f"CHECKSUM MISMATCH in {bin_path.name} / {name}: got {got_cs}, expected {expected_cs}"
                )
        all_runs.append(parsed)

    return all_runs, raw_logs


def main() -> int:
    ap = argparse.ArgumentParser(description="Run 3-way ESP32-C6 HIL benchmarks")
    ap.add_argument("--port", required=True, help="Explicit ESP32-C6 serial port")
    ap.add_argument("--runs", type=int, default=3, help="Hardware runs per binary (median reported; >= 1)")
    ap.add_argument("--only", action="append", default=[], help="Run only specific variant IDs (merges into JSON)")
    args = ap.parse_args()

    if args.runs < 1:
        raise ValueError("--runs must be >= 1")

    out_raw = REPO_ROOT / "results" / "raw"
    out_raw.mkdir(parents=True, exist_ok=True)
    json_path = out_raw / "esp32c6_bench_results.json"

    results: dict[str, dict] = {}
    if args.only and json_path.exists():
        results = json.loads(json_path.read_text())

    selected = [v for v in VARIANTS if not args.only or v["id"] in args.only]
    if not selected:
        raise ValueError(f"No variants matched --only={args.only}")

    run_provenance = {
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_head": cmd_version(["git", "-C", str(REPO_ROOT), "rev-parse", "--short", "HEAD"]),
        "blood": cmd_version([os.environ.get("BLOOD_BIN", shutil.which("blood") or os.path.expanduser("~/.blood/bin/blood")), "--version"]),
        "rustc": cmd_version(["rustc", "--version"]),
        "clang": cmd_version(["clang++", "--version"]),
        "esptool": cmd_version([find_esptool(), "version"]),
        "runs": args.runs,
    }
    if not args.only:
        results["_meta"] = {
            **run_provenance,
            "runs_per_variant": args.runs,
            "partial_merge": False,
        }
    else:
        existing_meta = dict(results.get("_meta", {}))
        existing_meta["partial_merge"] = True
        existing_meta["last_partial_update"] = run_provenance
        results["_meta"] = existing_meta

    for v in selected:
        vid = v["id"]
        elf = REPO_ROOT / v["elf"]
        bin_p = REPO_ROOT / v["bin"]
        if not elf.exists() or not bin_p.exists():
            raise FileNotFoundError(f"Missing build artifact for {vid}: {elf} / {bin_p}")

        print(f"[HIL] Flashing & measuring {vid:20s} ({v['label']})...", flush=True)
        runs_data, raw_logs = flash_and_capture(
            bin_p,
            args.port,
            expected_lang=v["lang"],
            expected_opt=v["expected_opt"],
            runs=args.runs,
        )
        (out_raw / f"{vid}.log").write_text("\n--- RUN SPLIT ---\n".join(raw_logs))

        medians: dict[str, int] = {}
        all_cycles: dict[str, list[int]] = {}
        for w in EXPECTED_CHECKSUMS:
            vals = [r[w][0] for r in runs_data]
            all_cycles[w] = vals
            medians[w] = int(round(statistics.median(vals)))

        secs = parse_sections(elf)
        traps = count_bounds_and_trap_calls(elf)
        results[vid] = {
            "id": vid,
            "label": v["label"],
            "lang": v["lang"],
            "expected_opt": v["expected_opt"],
            "bin_bytes": bin_p.stat().st_size,
            "elf_sha256": sha256_file(elf),
            "bin_sha256": sha256_file(bin_p),
            "sections": secs,
            "traps": traps,
            "cycles_median": medians,
            "cycles_all_runs": all_cycles,
            "checksums_verified": True,
            "provenance": run_provenance,
        }
        print(
            f"      OK (7/7 checksums) | "
            f"crc32={medians['crc32_slice']:,}  telem={medians['telemetry_parse']:,}  "
            f"fir={medians['dsp_fir_q15']:,}  mmio={medians['mmio_gpio_burst']:,}  "
            f"sm_cold={medians['cold_flash_state_machine_cold']:,}  "
            f"sm_warm={medians['cold_flash_state_machine_warm']:,}  "
            f"fnv={medians['fnv1a_4k']:,}",
            flush=True,
        )

    json_path.write_text(json.dumps(results, indent=2) + "\n")
    print(f"\nSaved verified hardware results to {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
