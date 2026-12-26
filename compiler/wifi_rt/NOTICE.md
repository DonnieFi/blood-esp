# Third-Party Notices (`compiler/wifi_rt/`)

## Espressif ESP32-C6 ROM Linker Scripts & Precompiled Wi-Fi/PHY Static Archives

The ROM symbol linker scripts in `compiler/wifi_rt/rom/` (`esp32c6.rom*.ld`,
`additional.ld`) and the 12 precompiled ESP32-C6 static libraries fetched by
`compiler/wifi_rt/fetch_blobs.py` into `compiler/wifi_rt/blobs/`:

- `libcoexist.a`
- `libcore.a`
- `libespnow.a`
- `libmesh.a`
- `libnet80211.a`
- `libphy.a`
- `libpp.a`
- `libprintf.a`
- `libregulatory.a`
- `libsmartconfig.a`
- `libwapi.a`
- `libwpa_supplicant.a`

originate from Espressif Systems (Shanghai) Co., Ltd. via
[`esp-rs/esp-wifi-sys`](https://github.com/esp-rs/esp-wifi-sys) (pinned commit
`86817c270ca5d63582fcf9b4d12935dcabcd7cca`, `esp-wifi-sys-esp32c6`) and ESP-IDF, and
are licensed under the **Apache License, Version 2.0** (Copyright Espressif Systems
(Shanghai) Co., Ltd.).

You may obtain a copy of the Apache License, Version 2.0 at:

  http://www.apache.org/licenses/LICENSE-2.0

All original `blood-esp` bare-metal runtime source files (`start_wifi.S`, `wifi_osi.c`,
`wifi_phy_c6.c`, `blood_rt_wifi.c`, `flash_store.c`, `wifi_rt.h`, `esp32c6_wifi.ld`,
`fetch_blobs.py`) are licensed under the repository MIT License (`../../LICENSE`).
