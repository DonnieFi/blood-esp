# `esp32c6` — Pure-Blood ESP32-C6 Peripheral Access Crate (PAC)

Auto-generated register addresses, bitmasks (`*_M`), field value masks (`*_V`), and bit shifts (`*_S`)
for the Espressif **ESP32-C6** (RISC-V RV32IMAC).

- **Source:** `~/.platformio/packages/framework-arduinoespressif32-libs/esp32c6/include/soc/esp32c6/register/soc` (or `$IDF_PATH/components/soc/esp32c6/register/soc`)
- **Generator:** [`pac/esp32c6_gen.py`](../esp32c6_gen.py)
- **Capabilities:** `caps: []` (pure compile-time `u32` constants, zero host access, zero runtime overhead)
- **Total generated constants:** 12769

## Modules

| Namespace | File | Constants |
|---|---|---|
| `esp32c6.base` | `base.blood` | 73 |
| `esp32c6.gpio` | `gpio.blood` | 2998 |
| `esp32c6.io_mux` | `io_mux.blood` | 240 |
| `esp32c6.uart0` | `uart0.blood` | 791 |
| `esp32c6.uart1` | `uart1.blood` | 791 |
| `esp32c6.systimer` | `systimer.blood` | 289 |
| `esp32c6.timg0` | `timg0.blood` | 259 |
| `esp32c6.timg1` | `timg1.blood` | 259 |
| `esp32c6.pcr` | `pcr.blood` | 980 |
| `esp32c6.hp_system` | `hp_system.blood` | 180 |
| `esp32c6.intmtx` | `intmtx.blood` | 411 |
| `esp32c6.gdma` | `gdma.blood` | 1534 |
| `esp32c6.gpspi2` | `gpspi2.blood` | 1035 |
| `esp32c6.i2c0` | `i2c0.blood` | 701 |
| `esp32c6.rmt` | `rmt.blood` | 755 |
| `esp32c6.ledc` | `ledc.blood` | 1314 |
| `esp32c6.lp_wdt` | `lp_wdt.blood` | 159 |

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
