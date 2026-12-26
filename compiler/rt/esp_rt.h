#ifndef BLOOD_ESP32C6_RT_H
#define BLOOD_ESP32C6_RT_H

#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ============================================================================
 * ESP32-C6 Bare-Metal Runtime & LTO-Inlinable Hardware Intrinsics
 * Shared identically by Blood, Rust, and C++ benchmarks for 100% fair HIL tests.
 * ============================================================================ */

#define ESP_IRAM_ATTR      __attribute__((section(".iram1.text")))
#define ESP_IRAM_FN(name)  __attribute__((section(".iram1.text." #name)))
#define ESP_FLASH_ATTR     __attribute__((section(".flash.text")))
#define ESP_FLASH_FN(name) __attribute__((section(".flash.text." #name)))
#define ESP_NOINLINE   __attribute__((noinline))

/* Volatile MMIO access (inlined to single lw/sw via Full-LTO) */
uint32_t esp_mmio_read32(uint32_t addr);
void     esp_mmio_write32(uint32_t addr, uint32_t val);
uint16_t esp_mmio_read16(uint32_t addr);
void     esp_mmio_write16(uint32_t addr, uint16_t val);
uint8_t  esp_mmio_read8(uint32_t addr);
void     esp_mmio_write8(uint32_t addr, uint8_t val);

/* ESP32-C6 HP Core Cycle Counter (CSR_PCCR_MACHINE = 0x7e2, 160 MHz = 6.25 ns/cycle) */
uint32_t esp_read_cycles(void);
void     esp_reset_cycles(void);

/* ESP32-C6 16 MHz SysTimer (independent of CPU frequency, 16 ticks = 1 us) */
uint64_t esp_systimer_ticks(void);
uint32_t esp_systimer_ticks_lo(void);

/* CPU / Memory / Cache primitives */
void     esp_fence(void);
void     esp_fence_i(void);
void     esp_wfi(void);
void     esp_icache_invalidate(void);
void     esp_delay_us(uint32_t us);
uint32_t esp_cpu_freq_mhz(void);
uint32_t esp_black_box_u32(uint32_t v);
uint64_t esp_black_box_u64(uint64_t v);
void     esp_compiler_barrier(void);

/* Zero-heap UART0 / ROM Console */
void     esp_uart_putc(uint8_t ch);
void     esp_uart_flush(void);
void     esp_uart_write(const uint8_t *ptr, uint32_t len);
void     esp_uart_puts(const char *s);
void     esp_uart_print_u32(uint32_t val);
void     esp_uart_print_hex32(uint32_t val);

/* Benchmark report helper: prints "BENCH:<name>:<cycles>:<checksum>\n" */
void     esp_bench_report(const char *name, uint32_t cycles, uint32_t checksum);
void     esp_bench_print_opt_label(void);

/* Entry point implemented by firmware (Blood, Rust, or C++) */
int      esp_app_main(void);

#ifdef __cplusplus
}
#endif

#endif /* BLOOD_ESP32C6_RT_H */
