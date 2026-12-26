#!/usr/bin/env python3
"""ESP32-C6 Peripheral Access Crate (PAC) generator for Blood.

Generates pure-Blood register, bitmask, and shift constants under `pac/esp32c6/`
from either:
  1. Espressif's official ESP32-C6 SoC register headers (`reg_base.h` + `*_reg.h`), or
  2. A standard CMSIS-SVD XML file (`--svd path/to/esp32c6.svd`).

Usage:
  python3 pac/esp32c6_gen.py
  python3 pac/esp32c6_gen.py --headers-dir /path/to/soc/esp32c6/register/soc --out-dir pac/esp32c6
  python3 pac/esp32c6_gen.py --svd esp32c6.svd --out-dir pac/esp32c6
"""

from __future__ import annotations

import argparse
import ast
import operator
import os
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

def default_headers_dir() -> Path:
    idf_path = os.environ.get("IDF_PATH")
    if idf_path:
        cand = Path(idf_path) / "components" / "soc" / "esp32c6" / "register" / "soc"
        if cand.is_dir():
            return cand
    return (
        Path.home()
        / ".platformio"
        / "packages"
        / "framework-arduinoespressif32-libs"
        / "esp32c6"
        / "include"
        / "soc"
        / "esp32c6"
        / "register"
        / "soc"
    )


def sanitize_display_path(p: Path) -> str:
    try:
        rel = p.resolve().relative_to(Path.home().resolve())
        return f"~/{rel.as_posix()}"
    except ValueError:
        return str(p)

BLOOD_KEYWORDS = {
    "as", "assert", "break", "bundle", "catch", "const", "continue", "default",
    "defer", "else", "enum", "errdefer", "extern", "fail", "fails", "false",
    "fn", "for", "from", "if", "impl", "in", "is", "layer", "let", "linear",
    "loop", "match", "move", "mut", "namespace", "needs", "priv", "provide",
    "pub", "requires", "ensures", "return", "self", "Self", "service", "shareable",
    "struct", "test", "trait", "true", "try", "type", "union", "view", "where",
    "while", "all", "race", "race_ok", "scope", "fork",
}

U32_MASK = 0xFFFF_FFFF

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.FloorDiv: operator.floordiv,
    ast.BitOr: operator.or_,
    ast.BitAnd: operator.and_,
    ast.BitXor: operator.xor,
    ast.LShift: operator.lshift,
    ast.RShift: operator.rshift,
}

_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Invert: operator.invert,
}


@dataclass(frozen=True)
class PeripheralSpec:
    module: str
    header: str
    base_macro: str
    strip_prefixes: Tuple[str, ...]
    param_base_macro: Optional[str] = None
    doc: str = ""


PERIPHERALS: Sequence[PeripheralSpec] = (
    PeripheralSpec(
        module="gpio",
        header="gpio_reg.h",
        base_macro="DR_REG_GPIO_BASE",
        strip_prefixes=("GPIO_",),
        doc="ESP32-C6 GPIO matrix and pin control registers.",
    ),
    PeripheralSpec(
        module="io_mux",
        header="io_mux_reg.h",
        base_macro="DR_REG_IO_MUX_BASE",
        strip_prefixes=("IO_MUX_",),
        doc="ESP32-C6 IO_MUX pad configuration registers.",
    ),
    PeripheralSpec(
        module="uart0",
        header="uart_reg.h",
        base_macro="DR_REG_UART_BASE",
        strip_prefixes=("UART_",),
        param_base_macro="REG_UART_BASE",
        doc="ESP32-C6 UART0 controller registers.",
    ),
    PeripheralSpec(
        module="uart1",
        header="uart_reg.h",
        base_macro="DR_REG_UART1_BASE",
        strip_prefixes=("UART_",),
        param_base_macro="REG_UART_BASE",
        doc="ESP32-C6 UART1 controller registers.",
    ),
    PeripheralSpec(
        module="systimer",
        header="systimer_reg.h",
        base_macro="DR_REG_SYSTIMER_BASE",
        strip_prefixes=("SYSTIMER_",),
        doc="ESP32-C6 16 MHz System Timer registers.",
    ),
    PeripheralSpec(
        module="timg0",
        header="timer_group_reg.h",
        base_macro="DR_REG_TIMERGROUP0_BASE",
        strip_prefixes=("TIMG_",),
        param_base_macro="REG_TIMG_BASE",
        doc="ESP32-C6 Timer Group 0 registers.",
    ),
    PeripheralSpec(
        module="timg1",
        header="timer_group_reg.h",
        base_macro="DR_REG_TIMERGROUP1_BASE",
        strip_prefixes=("TIMG_",),
        param_base_macro="REG_TIMG_BASE",
        doc="ESP32-C6 Timer Group 1 registers.",
    ),
    PeripheralSpec(
        module="pcr",
        header="pcr_reg.h",
        base_macro="DR_REG_PCR_BASE",
        strip_prefixes=("PCR_",),
        doc="ESP32-C6 Power/Clock/Reset (PCR) registers.",
    ),
    PeripheralSpec(
        module="hp_system",
        header="hp_system_reg.h",
        base_macro="DR_REG_HP_SYSTEM_BASE",
        strip_prefixes=("HP_SYSTEM_",),
        doc="ESP32-C6 High-Performance System registers.",
    ),
    PeripheralSpec(
        module="intmtx",
        header="interrupt_matrix_reg.h",
        base_macro="DR_REG_INTMTX_BASE",
        strip_prefixes=("INTMTX_", "INTERRUPT_CORE0_"),
        doc="ESP32-C6 Interrupt Matrix registers.",
    ),
    PeripheralSpec(
        module="gdma",
        header="gdma_reg.h",
        base_macro="DR_REG_GDMA_BASE",
        strip_prefixes=("GDMA_",),
        doc="ESP32-C6 General DMA (GDMA) controller registers.",
    ),
    PeripheralSpec(
        module="gpspi2",
        header="spi_reg.h",
        base_macro="DR_REG_SPI2_BASE",
        strip_prefixes=("SPI_",),
        param_base_macro="REG_SPI_BASE",
        doc="ESP32-C6 General-Purpose SPI2 (GPSPI2) controller registers.",
    ),
    PeripheralSpec(
        module="i2c0",
        header="i2c_reg.h",
        base_macro="DR_REG_I2C_EXT_BASE",
        strip_prefixes=("I2C_",),
        param_base_macro="REG_I2C_BASE",
        doc="ESP32-C6 I2C0 controller registers.",
    ),
    PeripheralSpec(
        module="rmt",
        header="rmt_reg.h",
        base_macro="DR_REG_RMT_BASE",
        strip_prefixes=("RMT_",),
        doc="ESP32-C6 Remote Control Transceiver (RMT) registers.",
    ),
    PeripheralSpec(
        module="ledc",
        header="ledc_reg.h",
        base_macro="DR_REG_LEDC_BASE",
        strip_prefixes=("LEDC_",),
        doc="ESP32-C6 LED PWM Controller (LEDC) registers.",
    ),
    PeripheralSpec(
        module="lp_wdt",
        header="lp_wdt_reg.h",
        base_macro="DR_REG_LP_WDT_BASE",
        strip_prefixes=("LP_WDT_",),
        doc="ESP32-C6 Low-Power Watchdog Timer (LP_WDT) registers.",
    ),
)


def strip_c_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    text = re.sub(r"//.*", "", text)
    return text


def format_u32(val: int, is_shift: bool = False) -> str:
    v = val & U32_MASK
    if is_shift or v < 32:
        return str(v)
    hi = (v >> 16) & 0xFFFF
    lo = v & 0xFFFF
    return f"0x{hi:04X}_{lo:04X}"


def sanitize_ident(raw: str, strip_prefixes: Sequence[str], used: set[str]) -> str:
    candidate = raw
    for prefix in strip_prefixes:
        if candidate.startswith(prefix):
            rest = candidate[len(prefix):]
            if rest and (rest[0].isalpha() or rest[0] == "_"):
                candidate = rest
                break
    if candidate in BLOOD_KEYWORDS or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", candidate):
        candidate = raw
    if candidate in BLOOD_KEYWORDS:
        candidate = f"REG_{candidate}"
    if candidate in used:
        candidate = raw
    while candidate in used:
        candidate = f"{candidate}_ALT"
    used.add(candidate)
    return candidate


def preprocess_c_expr(expr: str, param_base_macro: Optional[str], base_macro: str) -> Optional[str]:
    s = expr.strip()
    if not s:
        return None
    # Skip C statement helper macros
    if any(tok in s for tok in ("SET_PERI_REG", "CLEAR_PERI_REG", "REG_SET_", "REG_CLR_", "WRITE_PERI", "READ_PERI", "do{", ";")):
        return None
    if param_base_macro:
        s = re.sub(rf"\b{re.escape(param_base_macro)}\s*\(\s*i\s*\)", base_macro, s)
    # Strip C integer suffixes like U, UL, ULL, L on hex/decimal literals
    s = re.sub(r"\b(0[xX][0-9a-fA-F]+|\d+)[uUlL]+\b", r"\1", s)
    # Replace C BIT(n) with (1 << (n))
    s = re.sub(r"\bBIT\s*\(", "BIT(", s)
    # Replace integer division / with //
    s = s.replace("/", "//")
    return s


def eval_c_expr(expr: str, env: Dict[str, int]) -> Optional[int]:
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return None

    def _eval(node: ast.AST) -> Optional[int]:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, int):
            return int(node.value)
        if isinstance(node, ast.Name):
            return env.get(node.id)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            v = _eval(node.operand)
            return None if v is None else _UNARY_OPS[type(node.op)](v)
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            l = _eval(node.left)
            r = _eval(node.right)
            if l is None or r is None:
                return None
            if isinstance(node.op, ast.LShift) and (r < 0 or r >= 64):
                return None
            return _BIN_OPS[type(node.op)](l, r)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "BIT" and len(node.args) == 1:
                bit = _eval(node.args[0])
                if bit is None or bit < 0 or bit >= 32:
                    return None
                return 1 << bit
        return None

    res = _eval(tree)
    if res is None:
        return None
    return res & U32_MASK


def parse_header_defines(
    header_path: Path,
    base_env: Dict[str, int],
    param_base_macro: Optional[str] = None,
    base_macro: str = "",
) -> List[Tuple[str, int]]:
    raw_text = header_path.read_text(encoding="utf-8")
    # Join backslash-continued lines
    raw_text = re.sub(r"\\\n", " ", raw_text)
    pending: List[Tuple[str, str]] = []

    for line in raw_text.splitlines():
        m = re.match(r"^\s*#define\s+([A-Za-z_][A-Za-z0-9_]*)(\([^)]*\))?\s+(.*)$", line)
        if not m:
            continue
        name, params, rhs = m.group(1), m.group(2), m.group(3)
        if params is not None and params.strip() != "(i)":
            continue
        rhs = strip_c_comments(rhs).strip()
        expr = preprocess_c_expr(rhs, param_base_macro, base_macro)
        if expr is not None:
            pending.append((name, expr))

    env = dict(base_env)
    resolved: Dict[str, int] = {}
    order: List[str] = []

    # Fixed-point resolution so forward references (e.g. FOO_M referencing FOO_V/FOO_S) resolve cleanly
    for _ in range(8):
        progressed = False
        for name, expr in pending:
            if name in resolved:
                continue
            val = eval_c_expr(expr, env)
            if val is not None:
                resolved[name] = val
                env[name] = val
                order.append(name)
                progressed = True
        if not progressed:
            break

    # Preserve original header declaration order
    declared_order = [name for name, _ in pending if name in resolved]
    seen = set()
    result: List[Tuple[str, int]] = []
    for name in declared_order:
        if name not in seen:
            seen.add(name)
            result.append((name, resolved[name]))
    return result


def emit_blood_module(
    out_path: Path,
    namespace: str,
    doc: str,
    source_label: str,
    consts: Sequence[Tuple[str, int]],
    strip_prefixes: Sequence[str],
    extra_consts: Sequence[Tuple[str, int]] = (),
) -> int:
    used: set[str] = set()
    lines: List[str] = [
        f"// AUTO-GENERATED by pac/esp32c6_gen.py from {source_label}.",
        "// Do not edit by hand; re-run `python3 pac/esp32c6_gen.py` to regenerate.",
        f"// {doc}",
        f"namespace {namespace}",
        "",
    ]
    count = 0
    for name, val in extra_consts:
        ident = sanitize_ident(name, (), used)
        lines.append(f"pub const {ident}: u32 = {format_u32(val)}")
        count += 1
    if extra_consts:
        lines.append("")

    for raw_name, val in consts:
        ident = sanitize_ident(raw_name, strip_prefixes, used)
        is_shift = raw_name.endswith("_S")
        lines.append(f"pub const {ident}: u32 = {format_u32(val, is_shift=is_shift)}")
        count += 1

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return count


def generate_from_headers(headers_dir: Path, out_dir: Path) -> Dict[str, int]:
    reg_base_path = headers_dir / "reg_base.h"
    if not reg_base_path.is_file():
        raise FileNotFoundError(f"reg_base.h not found in {headers_dir}")

    base_defs = parse_header_defines(reg_base_path, {})
    base_env = dict(base_defs)
    # Add alias used by io_mux_reg.h
    if "DR_REG_IO_MUX_BASE" in base_env:
        base_env["REG_IO_MUX_BASE"] = base_env["DR_REG_IO_MUX_BASE"]

    stats: Dict[str, int] = {}
    stats["base"] = emit_blood_module(
        out_path=out_dir / "base.blood",
        namespace="esp32c6.base",
        doc="ESP32-C6 peripheral base addresses from reg_base.h.",
        source_label="reg_base.h",
        consts=base_defs,
        strip_prefixes=("DR_REG_",),
    )

    for spec in PERIPHERALS:
        header_path = headers_dir / spec.header
        if not header_path.is_file():
            raise FileNotFoundError(f"Header not found: {header_path}")
        if spec.base_macro not in base_env:
            raise KeyError(f"Base macro {spec.base_macro} not found in reg_base.h")

        defs = parse_header_defines(
            header_path=header_path,
            base_env=base_env,
            param_base_macro=spec.param_base_macro,
            base_macro=spec.base_macro,
        )
        # Skip REG_IO_MUX_BASE duplicate since BASE is emitted explicitly
        defs = [(k, v) for (k, v) in defs if k != "REG_IO_MUX_BASE"]
        stats[spec.module] = emit_blood_module(
            out_path=out_dir / f"{spec.module}.blood",
            namespace=f"esp32c6.{spec.module}",
            doc=spec.doc,
            source_label=spec.header,
            consts=defs,
            strip_prefixes=spec.strip_prefixes,
            extra_consts=[("BASE", base_env[spec.base_macro])],
        )

    return stats


def _svd_int(text: Optional[str], default: int = 0) -> int:
    if not text:
        return default
    t = text.strip()
    if t.startswith("#"):
        return int(t[1:], 2)
    return int(t, 0)


def generate_from_svd(svd_path: Path, out_dir: Path) -> Dict[str, int]:
    tree = ET.parse(svd_path)
    root = tree.getroot()
    peripherals_el = root.find("peripherals")
    if peripherals_el is None:
        raise ValueError(f"No <peripherals> element found in {svd_path}")

    raw_periphs: Dict[str, ET.Element] = {}
    for p in peripherals_el.findall("peripheral"):
        name = (p.findtext("name") or "").strip()
        if name:
            raw_periphs[name] = p

    base_consts: List[Tuple[str, int]] = []
    stats: Dict[str, int] = {}

    for name, p in raw_periphs.items():
        base_addr = _svd_int(p.findtext("baseAddress"))
        mod_name = re.sub(r"[^a-z0-9_]", "_", name.lower())
        if mod_name in BLOOD_KEYWORDS:
            mod_name = f"p_{mod_name}"
        base_consts.append((f"{name.upper()}_BASE", base_addr))

        derived = p.attrib.get("derivedFrom")
        regs_el = p.find("registers")
        if regs_el is None and derived and derived in raw_periphs:
            regs_el = raw_periphs[derived].find("registers")
        if regs_el is None:
            continue

        consts: List[Tuple[str, int]] = []
        for reg in regs_el.findall("register"):
            rname = (reg.findtext("name") or "").strip().upper()
            if not rname or "%s" in rname:
                continue
            offset = _svd_int(reg.findtext("addressOffset"))
            consts.append((f"{rname}_REG", (base_addr + offset) & U32_MASK))

            fields_el = reg.find("fields")
            if fields_el is None:
                continue
            for field in fields_el.findall("field"):
                fname = (field.findtext("name") or "").strip().upper()
                if not fname:
                    continue
                if field.findtext("bitOffset") is not None and field.findtext("bitWidth") is not None:
                    lsb = _svd_int(field.findtext("bitOffset"))
                    width = _svd_int(field.findtext("bitWidth"), 1)
                elif field.findtext("lsb") is not None and field.findtext("msb") is not None:
                    lsb = _svd_int(field.findtext("lsb"))
                    msb = _svd_int(field.findtext("msb"))
                    width = msb - lsb + 1
                else:
                    continue
                val_mask = ((1 << width) - 1) & U32_MASK
                mask = (val_mask << lsb) & U32_MASK
                consts.append((f"{rname}_{fname}_M", mask))
                consts.append((f"{rname}_{fname}_V", val_mask))
                consts.append((f"{rname}_{fname}_S", lsb))

        stats[mod_name] = emit_blood_module(
            out_path=out_dir / f"{mod_name}.blood",
            namespace=f"esp32c6.{mod_name}",
            doc=f"ESP32-C6 {name} registers from SVD.",
            source_label=svd_path.name,
            consts=consts,
            strip_prefixes=(f"{name.upper()}_",),
            extra_consts=[("BASE", base_addr)],
        )

    stats["base"] = emit_blood_module(
        out_path=out_dir / "base.blood",
        namespace="esp32c6.base",
        doc="ESP32-C6 peripheral base addresses from SVD.",
        source_label=svd_path.name,
        consts=base_consts,
        strip_prefixes=(),
    )
    return stats


def write_package_files(out_dir: Path, stats: Dict[str, int], source_desc: str) -> None:
    (out_dir / "package.blood").write_text(
        'Package {\n    name: "esp32c6"\n    caps: []\n}\n',
        encoding="utf-8",
    )

    rows = "\n".join(
        f"| `esp32c6.{mod}` | `{mod}.blood` | {cnt} |"
        for mod, cnt in stats.items()
    )
    total = sum(stats.values())
    readme = f"""# `esp32c6` — Pure-Blood ESP32-C6 Peripheral Access Crate (PAC)

Auto-generated register addresses, bitmasks (`*_M`), field value masks (`*_V`), and bit shifts (`*_S`)
for the Espressif **ESP32-C6** (RISC-V RV32IMAC).

- **Source:** `{source_desc}`
- **Generator:** [`pac/esp32c6_gen.py`](../esp32c6_gen.py)
- **Capabilities:** `caps: []` (pure compile-time `u32` constants, zero host access, zero runtime overhead)
- **Total generated constants:** {total}

## Modules

| Namespace | File | Constants |
|---|---|---|
{rows}

## Regenerating

```sh
# From Espressif's official ESP32-C6 register headers:
python3 pac/esp32c6_gen.py

# Or from a CMSIS-SVD file:
python3 pac/esp32c6_gen.py --svd /path/to/esp32c6.svd
```

## Verifying

```sh
cd pac/esp32c6
blood check
blood test
```
"""
    (out_dir / "README.md").write_text(readme, encoding="utf-8")


def write_hal_regs(headers_dir: Path, hal_regs_path: Path) -> int:
    """Emit a compact, self-contained `esp_hal.regs` module for `hal/esp_hal/` from the same headers."""
    reg_base_path = headers_dir / "reg_base.h"
    base_defs = parse_header_defines(reg_base_path, {})
    base_env = dict(base_defs)
    if "DR_REG_IO_MUX_BASE" in base_env:
        base_env["REG_IO_MUX_BASE"] = base_env["DR_REG_IO_MUX_BASE"]

    selections: Sequence[Tuple[str, str, str, Optional[str], Sequence[str]]] = (
        (
            "gpio",
            "gpio_reg.h",
            "DR_REG_GPIO_BASE",
            None,
            (
                "GPIO_OUT_REG", "GPIO_OUT_W1TS_REG", "GPIO_OUT_W1TC_REG",
                "GPIO_ENABLE_REG", "GPIO_ENABLE_W1TS_REG", "GPIO_ENABLE_W1TC_REG",
                "GPIO_IN_REG", "GPIO_FUNC0_OUT_SEL_CFG_REG",
            ),
        ),
        (
            "io_mux",
            "io_mux_reg.h",
            "DR_REG_IO_MUX_BASE",
            None,
            (
                "IO_MUX_GPIO0_REG", "IO_MUX_GPIO8_REG", "IO_MUX_GPIO30_REG",
                "MCU_SEL_S", "MCU_SEL_M", "FUN_IE", "FUN_PU", "FUN_PD",
            ),
        ),
        (
            "uart0",
            "uart_reg.h",
            "DR_REG_UART_BASE",
            "REG_UART_BASE",
            (
                "UART_FIFO_REG", "UART_STATUS_REG",
                "UART_TXFIFO_CNT_M", "UART_TXFIFO_CNT_S", "UART_RXFIFO_CNT_M",
            ),
        ),
        (
            "systimer",
            "systimer_reg.h",
            "DR_REG_SYSTIMER_BASE",
            None,
            (
                "SYSTIMER_CONF_REG", "SYSTIMER_UNIT0_OP_REG",
                "SYSTIMER_TIMER_UNIT0_UPDATE", "SYSTIMER_TIMER_UNIT0_VALUE_VALID",
                "SYSTIMER_UNIT0_VALUE_HI_REG", "SYSTIMER_UNIT0_VALUE_LO_REG",
            ),
        ),
        (
            "gdma",
            "gdma_reg.h",
            "DR_REG_GDMA_BASE",
            None,
            (
                "GDMA_OUT_INT_RAW_CH0_REG", "GDMA_OUT_INT_RAW_CH1_REG", "GDMA_OUT_INT_RAW_CH2_REG",
                "GDMA_OUT_INT_ENA_CH0_REG", "GDMA_OUT_INT_ENA_CH1_REG", "GDMA_OUT_INT_ENA_CH2_REG",
                "GDMA_OUT_INT_CLR_CH0_REG", "GDMA_OUT_INT_CLR_CH1_REG", "GDMA_OUT_INT_CLR_CH2_REG",
                "GDMA_OUT_CONF0_CH0_REG", "GDMA_OUT_CONF0_CH1_REG", "GDMA_OUT_CONF0_CH2_REG",
                "GDMA_OUT_LINK_CH0_REG", "GDMA_OUT_LINK_CH1_REG", "GDMA_OUT_LINK_CH2_REG",
                "GDMA_OUT_PERI_SEL_CH0_REG", "GDMA_OUT_PERI_SEL_CH1_REG", "GDMA_OUT_PERI_SEL_CH2_REG",
                "GDMA_OUT_RST_CH0", "GDMA_OUTLINK_ADDR_CH0",
                "GDMA_OUTLINK_STOP_CH0", "GDMA_OUTLINK_START_CH0",
                "GDMA_OUT_DONE_CH0_INT_RAW", "GDMA_OUT_EOF_CH0_INT_RAW", "GDMA_OUT_TOTAL_EOF_CH0_INT_RAW",
            ),
        ),
        (
            "gpspi2",
            "spi_reg.h",
            "DR_REG_SPI2_BASE",
            "REG_SPI_BASE",
            (
                "SPI_CMD_REG", "SPI_ADDR_REG", "SPI_CTRL_REG", "SPI_CLOCK_REG",
                "SPI_USER_REG", "SPI_USER1_REG", "SPI_USER2_REG", "SPI_MS_DLEN_REG",
                "SPI_MISC_REG", "SPI_DMA_CONF_REG", "SPI_DMA_INT_CLR_REG", "SPI_DMA_INT_RAW_REG",
                "SPI_W0_REG", "SPI_W1_REG", "SPI_W2_REG", "SPI_W15_REG",
                "SPI_SLAVE_REG", "SPI_CLK_GATE_REG",
                "SPI_UPDATE", "SPI_USR", "SPI_DOUTDIN", "SPI_USR_MOSI", "SPI_USR_MISO",
                "SPI_CK_OUT_EDGE", "SPI_CK_IDLE_EDGE",
                "SPI_DMA_AFIFO_RST", "SPI_RX_AFIFO_RST", "SPI_DMA_TX_ENA", "SPI_DMA_RX_ENA",
                "SPI_TRANS_DONE_INT_RAW",
                "SPI_CLK_EN", "SPI_MST_CLK_ACTIVE", "SPI_MST_CLK_SEL",
                "SPI_CLKDIV_PRE_V", "SPI_CLKDIV_PRE_S",
                "SPI_CLKCNT_N_V", "SPI_CLKCNT_N_S",
                "SPI_CLKCNT_H_V", "SPI_CLKCNT_H_S",
                "SPI_CLKCNT_L_V", "SPI_CLKCNT_L_S",
            ),
        ),
    )

    lines: List[str] = [
        "// AUTO-GENERATED by pac/esp32c6_gen.py --hal-regs from Espressif ESP32-C6 headers.",
        "// Matches `pac/esp32c6` bit-for-bit so `hal/esp_hal` compiles both standalone and in a workspace.",
        "",
    ]
    total = 0
    for mod, header, base_macro, param_base, wanted in selections:
        parsed = dict(parse_header_defines(headers_dir / header, base_env, param_base, base_macro))
        lines.append(f"namespace esp_hal.regs.{mod}")
        lines.append("")
        lines.append(f"pub const BASE: u32 = {format_u32(base_env[base_macro])}")
        total += 1
        strip_prefix = f"{mod.upper()}_"
        if mod == "uart0":
            strip_prefix = "UART_"
        elif mod == "gpspi2":
            strip_prefix = "SPI_"
        used: set[str] = {"BASE"}
        for raw_name in wanted:
            if raw_name not in parsed:
                raise KeyError(f"Expected macro {raw_name} missing in {header}")
            ident = sanitize_ident(raw_name, (strip_prefix,), used)
            is_shift = raw_name.endswith("_S")
            lines.append(f"pub const {ident}: u32 = {format_u32(parsed[raw_name], is_shift=is_shift)}")
            total += 1
        lines.append("")

    hal_regs_path.parent.mkdir(parents=True, exist_ok=True)
    hal_regs_path.write_text("\n".join(lines), encoding="utf-8")
    return total


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Generate Blood ESP32-C6 PAC modules.")
    parser.add_argument(
        "--headers-dir",
        type=Path,
        default=default_headers_dir(),
        help="Directory containing Espressif reg_base.h and *_reg.h headers.",
    )
    parser.add_argument(
        "--svd",
        type=Path,
        default=None,
        help="Optional CMSIS-SVD XML file instead of Espressif C register headers.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "esp32c6",
        help="Output Blood package directory (default: pac/esp32c6).",
    )
    parser.add_argument(
        "--hal-regs",
        type=Path,
        default=None,
        help="Optional path to also emit compact `esp_hal.regs` constants for standalone `hal/esp_hal`.",
    )
    args = parser.parse_args(argv)
    args.out_dir.mkdir(parents=True, exist_ok=True)

    if args.svd is not None:
        stats = generate_from_svd(args.svd, args.out_dir)
        source_desc = sanitize_display_path(args.svd)
    else:
        stats = generate_from_headers(args.headers_dir, args.out_dir)
        source_desc = sanitize_display_path(args.headers_dir)

    write_package_files(args.out_dir, stats, source_desc)
    total = sum(stats.values())
    print(f"Generated {len(stats)} modules ({total} constants) into {args.out_dir}")
    for mod, cnt in stats.items():
        print(f"  esp32c6.{mod:<12} {cnt:5d} constants")
    if args.hal_regs is not None and args.svd is None:
        hal_cnt = write_hal_regs(args.headers_dir, args.hal_regs)
        print(f"Generated {hal_cnt} HAL register constants into {args.hal_regs}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
