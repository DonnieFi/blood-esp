#!/usr/bin/env python3
"""
Reproducible 3-Way ESP32-C6 Hardware-in-the-Loop (HIL) Benchmark Runner

Flashes each compiled firmware variant (Blood, Rust no_std, C++20) to the
physical ESP32-C6 (strictly enforcing --chip esp32c6 and explicit --port),
captures live 160 MHz CSR_PCCR_MACHINE cycle counts over UART0, validates all
7 reference checksums bit-for-bit, inspects ELF sections (`llvm-size -A`) and
disassembly trap/bounds-check counts (`llvm-objdump -d`), and saves raw + JSON
results to results/raw/.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import select
import shutil
import struct
import subprocess
import sys
import termios
import time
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
        "label": "Blood (Auto Hot-IRAM -O3 / Cold-Flash -Oz)",
        "lang": "blood",
        "elf": "bench/blood_bench/build/blood_auto.elf",
        "bin": "bench/blood_bench/build/blood_auto.bin",
    },
    {
        "id": "blood_flash",
        "label": "Blood (Flash-only -O3)",
        "lang": "blood",
        "elf": "bench/blood_bench/build/blood_flash.elf",
        "bin": "bench/blood_bench/build/blood_flash.bin",
    },
    {
        "id": "blood_oz",
        "label": "Blood (Flash -Oz)",
        "lang": "blood",
        "elf": "bench/blood_bench/build/blood_oz.elf",
        "bin": "bench/blood_bench/build/blood_oz.bin",
    },
    {
        "id": "rust_o3",
        "label": "Rust no_std (Safe, -O3 fat-LTO, Flash)",
        "lang": "rust",
        "elf": "bench/rust_bench/build/rust_o3.elf",
        "bin": "bench/rust_bench/build/rust_o3.bin",
    },
    {
        "id": "rust_oz",
        "label": "Rust no_std (Safe, -Oz fat-LTO, Flash)",
        "lang": "rust",
        "elf": "bench/rust_bench/build/rust_oz.elf",
        "bin": "bench/rust_bench/build/rust_oz.bin",
    },
    {
        "id": "cpp_o3",
        "label": "C++20 Clang 23 (-O3 LTO, Flash)",
        "lang": "cpp20",
        "elf": "bench/cpp_bench/build/cpp_o3.elf",
        "bin": "bench/cpp_bench/build/cpp_o3.bin",
    },
    {
        "id": "cpp_oz",
        "label": "C++20 Clang 23 (-Oz LTO, Flash)",
        "lang": "cpp20",
        "elf": "bench/cpp_bench/build/cpp_oz.elf",
        "bin": "bench/cpp_bench/build/cpp_oz.bin",
    },
    {
        "id": "cpp_o3_iram",
        "label": "C++20 Clang 23 (-O3 LTO, Manual IRAM_ATTR)",
        "lang": "cpp20",
        "elf": "bench/cpp_bench/build/cpp_o3_iram.elf",
        "bin": "bench/cpp_bench/build/cpp_o3_iram.bin",
    },
]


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


def count_bounds_and_trap_calls(elf_path: Path) -> dict[str, int]:
    out = subprocess.check_output(["llvm-objdump", "-d", str(elf_path)], text=True)
    bounds_calls = 0
    requires_calls = 0
    panic_calls = 0
    for line in out.splitlines():
        if "\tjal" not in line and "\tj\t" not in line:
            continue
        if "panic_bounds_check" in line or "__blood_trap_bounds" in line:
            bounds_calls += 1
        elif "__blood_trap_requires" in line:
            requires_calls += 1
        elif "panicking" in line or "__blood_trap_" in line:
            panic_calls += 1
    return {
        "bounds_check_calls": bounds_calls,
        "requires_trap_calls": requires_calls,
        "other_panic_calls": panic_calls,
    }


def find_esptool() -> str:
    for cand in (os.environ.get("BLOOD_ESP_ESPTOOL"), shutil.which("esptool"), shutil.which("esptool.py")):
        if cand and os.path.isfile(cand):
            return cand
    raise FileNotFoundError("Could not locate `esptool` or `esptool.py`")


def flash_and_capture(bin_path: Path, port: str, runs: int = 3) -> tuple[list[dict[str, tuple[int, str]]], list[str]]:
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

    for _ in range(runs):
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
            set_lines(False, False)

            buf = bytearray()
            deadline = time.time() + 6.0
            while time.time() < deadline:
                r, _, _ = select.select([fd], [], [], 0.1)
                if r:
                    chunk = os.read(fd, 4096)
                    if chunk:
                        buf.extend(chunk)
                        if b"=== BENCH_DONE ===" in buf:
                            time.sleep(0.05)
                            break
        finally:
            os.close(fd)

        text = buf.decode("utf-8", errors="replace")
        raw_logs.append(text)
        parsed: dict[str, tuple[int, str]] = {}
        for m in re.finditer(r"BENCH:([a-zA-Z0-9_]+):(\d+):(0x[0-9a-fA-F]{8})", text):
            name, cyc, cs = m.group(1), int(m.group(2)), m.group(3).lower()
            parsed[name] = (cyc, cs)
        if len(parsed) != len(EXPECTED_CHECKSUMS):
            raise RuntimeError(
                f"Incomplete benchmark output from {bin_path.name}: got {list(parsed.keys())}\n{text}"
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
    ap.add_argument("--runs", type=int, default=3, help="Hardware runs per binary (median reported)")
    ap.add_argument("--only", action="append", default=[], help="Run only specific variant IDs")
    args = ap.parse_args()

    out_raw = REPO_ROOT / "results" / "raw"
    out_raw.mkdir(parents=True, exist_ok=True)

    results: dict[str, dict] = {}
    selected = [v for v in VARIANTS if not args.only or v["id"] in args.only]

    for v in selected:
        vid = v["id"]
        elf = REPO_ROOT / v["elf"]
        bin_p = REPO_ROOT / v["bin"]
        if not elf.exists() or not bin_p.exists():
            raise FileNotFoundError(f"Missing build artifact for {vid}: {elf} / {bin_p}")

        print(f"[HIL] Flashing & measuring {vid:12s} ({v['label']})...", flush=True)
        runs_data, raw_logs = flash_and_capture(bin_p, args.port, runs=args.runs)
        (out_raw / f"{vid}.log").write_text("\n--- RUN SPLIT ---\n".join(raw_logs))

        medians: dict[str, int] = {}
        all_cycles: dict[str, list[int]] = {}
        for w in EXPECTED_CHECKSUMS:
            vals = sorted(r[w][0] for r in runs_data)
            all_cycles[w] = vals
            medians[w] = vals[len(vals) // 2]

        secs = parse_sections(elf)
        traps = count_bounds_and_trap_calls(elf)
        results[vid] = {
            "id": vid,
            "label": v["label"],
            "lang": v["lang"],
            "bin_bytes": bin_p.stat().st_size,
            "sections": secs,
            "traps": traps,
            "cycles_median": medians,
            "cycles_all_runs": all_cycles,
            "checksums_verified": True,
        }
        print(
            f"      OK (7/7 checksums verified) | "
            f"crc32={medians['crc32_slice']:,}  telem={medians['telemetry_parse']:,}  "
            f"fir={medians['dsp_fir_q15']:,}  mmio={medians['mmio_gpio_burst']:,}  "
            f"sm_cold={medians['cold_flash_state_machine_cold']:,}  "
            f"sm_warm={medians['cold_flash_state_machine_warm']:,}  "
            f"fnv={medians['fnv1a_4k']:,}",
            flush=True,
        )

    json_path = out_raw / "esp32c6_bench_results.json"
    json_path.write_text(json.dumps(results, indent=2) + "\n")
    print(f"\nSaved verified hardware results to {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
