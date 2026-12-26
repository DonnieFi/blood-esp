# `esp_hal` — Pure-Blood Bare-Metal ESP32-C6 HAL

A zero-cost, zero-`unsafe` (for callers), zero-heap Blood Hardware Abstraction Layer
for the Espressif **ESP32-C6** (RISC-V RV32IMAC).

## Why Blood on ESP32-C6

| Capability | Module | Guarantee |
|---|---|---|
| **Static Effect Monomorphization** | `mmio.blood`, `sim.blood` | `needs { esp_hal.EspBus }` compiles to single-instruction LTO-inlined `lw`/`sw`/`csrr` under `provide { esp_hal.Hardware }`, and swaps to a deterministic in-memory simulator under `provide { esp_hal.SimBus }` for sub-second Linux host tests. |
| **Refinement-Typed Pins & Channels** | `gpio.blood`, `dma.blood` | `pub type Pin = u8 where self <= 30` and `pub type Channel = u8 where self <= 2` reject invalid pins/channels at compile time with zero runtime branch overhead. |
| **Linear DMA Handle Lifecycle** | `dma.blood`, `spi.blood` | `pub linear struct DmaTransfer` cannot be dropped or forgotten — every code path must consume the handle via `wait_complete(move tx)` or `cancel(move tx)` (it enforces transfer handle consumption rather than exclusive buffer/channel borrowing). |
| **Compile-Checked Zero Heap** | `uart.blood`, `hal_tests.blood` | Hot-path GPIO, Timer, UART formatting, SPI, and DMA routines pass `@budget(max_heap_allocs: 0)`. |

## `RawEsp` Hardware Intrinsics (`compiler/rt/` ABI)

| Blood `RawEsp` Method | C/LLVM Symbol | Signature |
|---|---|---|
| `RawEsp.mmio_read32` | `esp_mmio_read32` | `uint32_t esp_mmio_read32(uint32_t addr)` |
| `RawEsp.mmio_write32` | `esp_mmio_write32` | `void esp_mmio_write32(uint32_t addr, uint32_t val)` |
| `RawEsp.read_cycles` | `esp_read_cycles` | `uint32_t esp_read_cycles(void)` |
| `RawEsp.delay_us` | `esp_delay_us` | `void esp_delay_us(uint32_t us)` |
| `RawEsp.fence` | `esp_fence` | `void esp_fence(void)` |
| `RawEsp.uart_putc` | `esp_uart_putc` | `void esp_uart_putc(uint8_t ch)` |

## Verification

```sh
cd hal/esp_hal
blood check
blood lint
blood test
blood build esp_hal.hardware_ir_smoke --release --emit ir --target wasm32-unknown-unknown -o /tmp/esp_hal_ir
```
