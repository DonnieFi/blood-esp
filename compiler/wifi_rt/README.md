# `compiler/wifi_rt/` — Bare-Metal ESP32-C6 Wi-Fi & QSPI Flash Runtime

A freestanding, zero-ESP-IDF, zero-FreeRTOS, zero-lwIP bare-metal Wi-Fi runtime for
the **ESP32-C6** (RISC-V RV32IMAC). It links Espressif's precompiled RF/PHY/MAC static
archives behind a compact preemptive RV32 RTOS and exposes raw 802.3 Ethernet frames
directly to pure-Blood [`net/blood_net/`](../../net/blood_net/README.md).

## Architecture

| File | Role |
|---|---|
| `start_wifi.S` | Cold boot (`_start`), 256-byte-aligned vectored `mtvec` table (`.option norvc` guaranteeing 4-byte `j` entries), PLIC IRQ trampoline, CLINT MSIP 32-register preemptive context switcher, and IRAM exception entry. |
| `wifi_osi.c` | 16-byte-aligned coalescing free-list heap (`rtos_malloc`, `rtos_malloc_aligned`, `rtos_calloc`, `rtos_realloc`, `rtos_free`), 10-task preemptive priority scheduler, 1 kHz `SYSTIMER_TARGET0` tick + timer daemon, semaphores/mutexes/queues, 127-field ESP32-C6 `wifi_osi_funcs_t`, Mask ROM syscall table (`0x4087ffd4`), and 100% IRAM+ROM `wifi_rt_on_exception` handler (zero Flash `.rodata` loads). |
| `wifi_phy_c6.c` | ESP32-C6 early hardware bringup (APM disable, WDT disable, 160 MHz PLL, PMU/I2C RF power-up), `register_chipv7_phy` calibration, SoftAP + WPA2-PSK STA bringup, and 12-slot raw 802.3 RX ring + TX bridge. |
| `blood_rt_wifi.c` | Full-LTO-inlinable ESP32-C6 intrinsics (`esp_mmio_*`, `esp_read_cycles`, `esp_icache_invalidate`, `esp_uart_*`), Blood 0.0.25 runtime globals & scoped arena hooks (`__blood_arena_drops`, `BLOOD_MIN_ALIGN = 16`), per-function `.flash.text.<fn>` traps & shift-safe 64-bit div helpers, parameterized SoftAP/STA config, and optional static BSS stream bridge (`wifi_rt_br_*`). |
| `flash_store.c` | Crash-safe, power-loss-safe double-buffered A/B QSPI Flash store at `0x3E0000`/`0x3E4000` (16 KB/slot, 16,368 B max payload, IEEE CRC-32, atomic header-last commit, 100% XIP-safe IRAM functions). Exports `esp_flash_*` and `wifi_flash_*`. |
| `esp32c6_wifi.ld` | Linker script mapping Flash XIP (`0x42000020`), IRAM/DRAM (`0x40800000..0x4086E000`), BSS/arena, Wi-Fi heap, and configurable main stack (defaults to 64 KB via `DEFINED(_wifi_main_stack_size)`; override with `--defsym=_wifi_main_stack_size=...` in any argument position). |
| `rom/*.ld` | ESP32-C6 Mask ROM symbol tables (`esp32c6.rom*.ld`, `additional.ld`). |
| `fetch_blobs.py` | SHA-256-pinned fetcher & verifier for the 12 Espressif RF/PHY `.a` blobs (stored gitignored in `blobs/`). |

## Fetching the Precompiled Espressif RF Blobs

The 12 Espressif ESP32-C6 static archives (~12.5 MB total) are **not** committed to git.
Fetch and verify them once before building Wi-Fi firmware:

```sh
python3 compiler/wifi_rt/fetch_blobs.py
```

Or copy + verify from an existing local cache:

```sh
python3 compiler/wifi_rt/fetch_blobs.py --from-dir /path/to/blobs
python3 compiler/wifi_rt/fetch_blobs.py --check
```

## Build-Time Macros (`blood_rt_wifi.c`)

| Macro | Default | Description |
|---|---|---|
| `BLOOD_ESP_APP_NAME` | `"blood-esp32c6-wifi"` | `esp_app_desc_t.project_name` |
| `BLOOD_WIFI_AP_SSID` | `"BLOOD-ESP"` | Open SoftAP SSID used by `wifi_rt_start_open_ap()` |
| `BLOOD_WIFI_STA_MODE` | unset (`0`) | Set to `1` to connect to an external AP in STA mode |
| `BLOOD_WIFI_STA_SSID` | `""` | STA SSID when `BLOOD_WIFI_STA_MODE=1` |
| `BLOOD_WIFI_STA_PASS` | `""` | STA WPA2 passphrase when `BLOOD_WIFI_STA_MODE=1` |

See [`NOTICE.md`](NOTICE.md) for Apache-2.0 attribution covering the Espressif ROM linker
scripts and fetched RF blobs.
