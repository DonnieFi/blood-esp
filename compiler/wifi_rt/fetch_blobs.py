#!/usr/bin/env python3
"""
Fetch and SHA-256 verify the 12 precompiled Espressif ESP32-C6 Wi-Fi/PHY static
archives (`.a`) from `esp-rs/esp-wifi-sys` into `compiler/wifi_rt/blobs/`.

Usage:
  python3 compiler/wifi_rt/fetch_blobs.py
  python3 compiler/wifi_rt/fetch_blobs.py --from-dir /path/to/local/blobs
  python3 compiler/wifi_rt/fetch_blobs.py --check
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

PINNED_COMMIT = "86817c270ca5d63582fcf9b4d12935dcabcd7cca"
BASE_URL = (
    f"https://raw.githubusercontent.com/esp-rs/esp-wifi-sys/"
    f"{PINNED_COMMIT}/esp-wifi-sys-esp32c6/libs"
)

BLOBS: dict[str, str] = {
    "libcoexist.a":        "86b40f13090563c026cf531e8173260778f6e236791aa540b0cf82ce86d2dca7",
    "libcore.a":           "2177652780cfde29ff7f2000299a41408bfc65fdf3df49d5ba71211badd84a5b",
    "libespnow.a":         "ceec66eea0cd5a597285d7cdf4fa650f8c30718c792a91ff35e741958848bd86",
    "libmesh.a":           "26c053e45fc4b75c9ea3ee1fcd5bfd7785b97dce9124161075e83e6693983067",
    "libnet80211.a":       "6cd630f338006fdb7dde1f895eeceff653b1c97fdc8e6b7daeac20759690edbf",
    "libphy.a":            "70329c52a77fd518f97763e048e12d730ee01ea4dca9c73d456abe7834a097c1",
    "libpp.a":             "4be44aeb1df591f15ca711fa09ffb9c39cb3f46b139545c9043bbc40fa31f0d6",
    "libprintf.a":         "5bcc597df5323744b9f4b3f549bd5b07e68616fc17ff15582fa8470bc506e796",
    "libregulatory.a":     "0d59b155ca4aeffb2cd8bdd4e4635f6068f0db09633162b2b7b11ad294a68f19",
    "libsmartconfig.a":    "cd891316ade55231a991c753c53efffa0d38a034289ca44f6834301bc39135a8",
    "libwapi.a":           "72f37d369a015ff7db679710f7d859cea89189800924df9103ab83c9f565e663",
    "libwpa_supplicant.a": "5140dfd16605d4545708fffe91bc5f505dad8e24632508a5e569a9f92b259852",
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def check_blobs(out_dir: Path) -> int:
    ok = True
    for name, expected in BLOBS.items():
        target = out_dir / name
        if not target.is_file():
            print(f"MISSING  {name} (expected in {out_dir})", file=sys.stderr)
            ok = False
            continue
        actual = sha256_file(target)
        if actual != expected:
            print(
                f"MISMATCH {name}\n  expected: {expected}\n  actual:   {actual}",
                file=sys.stderr,
            )
            ok = False
        else:
            print(f"OK       {name} ({target.stat().st_size:,} B)")
    if not ok:
        print(
            f"\nVerification FAILED for {out_dir}. Run `python3 {Path(__file__).name}` to fetch.",
            file=sys.stderr,
        )
        return 1
    print(f"\nAll {len(BLOBS)} ESP32-C6 Wi-Fi blobs verified (commit {PINNED_COMMIT[:12]}).")
    return 0


def install_verified(src_tmp: Path, dst: Path, name: str, expected: str) -> None:
    actual = sha256_file(src_tmp)
    if actual != expected:
        src_tmp.unlink(missing_ok=True)
        raise RuntimeError(
            f"SHA-256 mismatch for {name}:\n  expected: {expected}\n  actual:   {actual}"
        )
    os.replace(src_tmp, dst)


def fetch_all(out_dir: Path, from_dir: Path | None, force: bool) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    if from_dir is not None and not from_dir.is_dir():
        print(f"Error: --from-dir path does not exist or is not a directory: {from_dir}", file=sys.stderr)
        return 1

    for name, expected in BLOBS.items():
        dst = out_dir / name
        if not force and dst.is_file() and sha256_file(dst) == expected:
            print(f"CACHED   {name} ({dst.stat().st_size:,} B)")
            continue

        fd, tmp_name = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=str(out_dir))
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            if from_dir is not None:
                src = from_dir / name
                if not src.is_file():
                    raise FileNotFoundError(f"Missing blob in --from-dir: {src}")
                shutil.copyfile(src, tmp_path)
                install_verified(tmp_path, dst, name, expected)
                print(f"COPIED   {name} ({dst.stat().st_size:,} B)")
            else:
                url = f"{BASE_URL}/{name}"
                req = urllib.request.Request(url, headers={"User-Agent": "blood-esp-fetch-blobs/1.0"})
                with urllib.request.urlopen(req, timeout=60) as resp, tmp_path.open("wb") as out_f:
                    shutil.copyfileobj(resp, out_f)
                install_verified(tmp_path, dst, name, expected)
                print(f"FETCHED  {name} ({dst.stat().st_size:,} B)")
        except (OSError, urllib.error.URLError, RuntimeError) as exc:
            tmp_path.unlink(missing_ok=True)
            print(f"ERROR    {name}: {exc}", file=sys.stderr)
            return 1

    return check_blobs(out_dir)


def main() -> int:
    default_out = Path(__file__).resolve().parent / "blobs"
    ap = argparse.ArgumentParser(
        description="Fetch and SHA-256 verify ESP32-C6 Wi-Fi/PHY static blobs for blood-esp."
    )
    ap.add_argument(
        "--out-dir",
        type=Path,
        default=default_out,
        help=f"Destination directory for `.a` blobs (default: {default_out})",
    )
    ap.add_argument(
        "--from-dir",
        type=Path,
        default=None,
        help="Copy blobs from a local directory instead of downloading over HTTPS.",
    )
    ap.add_argument(
        "--check",
        action="store_true",
        help="Verify that all 12 pinned blobs exist and match their SHA-256 digests.",
    )
    ap.add_argument(
        "--force",
        action="store_true",
        help="Re-copy or re-download blobs even if already present and verified.",
    )
    args = ap.parse_args()

    if args.check:
        return check_blobs(args.out_dir.resolve())
    return fetch_all(
        out_dir=args.out_dir.resolve(),
        from_dir=args.from_dir.resolve() if args.from_dir else None,
        force=args.force,
    )


if __name__ == "__main__":
    raise SystemExit(main())
