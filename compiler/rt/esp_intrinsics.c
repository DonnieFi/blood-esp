/* ============================================================================
 * ESP32-C6 Hardware Intrinsics (Compiled to LLVM IR for Full-LTO Inlining!)
 *
 * When linked via llvm-link + opt -O3 with Blood LLVM IR, every MMIO read/write
 * and cycle-counter read collapses to a SINGLE RV32IMAC instruction (lw/sw/csrr)!
 * ============================================================================ */

#include "esp_rt.h"

/* Official ESP32-C6 ROM symbols (provided by esp32c6.ld) */
extern int  ets_printf(const char *fmt, ...);
extern void ets_delay_us(uint32_t us);
extern void ets_update_cpu_frequency(uint32_t ticks_per_us);
extern int  uart_tx_one_char(uint8_t c);
extern void uart_tx_flush(uint8_t uart_no);
extern void Cache_Invalidate_ICache_Items(uint32_t addr, uint32_t items);

/* Register addresses from ESP32-C6 reg_base.h */
#define TIMG0_WDTCONFIG0_REG    0x60008048u
#define TIMG0_WDTWPROTECT_REG   0x60008064u
#define TIMG1_WDTCONFIG0_REG    0x60009048u
#define TIMG1_WDTWPROTECT_REG   0x60009064u
#define LP_WDT_CONFIG0_REG      0x600B1C00u
#define LP_WDT_WPROTECT_REG     0x600B1C18u
#define LP_WDT_SWD_CONFIG_REG   0x600B1C1Cu
#define LP_WDT_SWD_WPROTECT_REG 0x600B1C20u
#define WDT_WKEY_VALUE          0x50D83AA1u

#define SYSTIMER_CONF_REG           0x6000A000u
#define SYSTIMER_UNIT0_OP_REG       0x6000A004u
#define SYSTIMER_UNIT0_VALUE_HI_REG 0x6000A040u
#define SYSTIMER_UNIT0_VALUE_LO_REG 0x6000A044u

#define PCR_SYSCLK_CONF_REG     0x60096110u
#define PCR_CPU_FREQ_CONF_REG   0x60096118u
#define PCR_AHB_FREQ_CONF_REG   0x6009611Cu

/* ============================================================================
 * Hot LTO-Inlinable Hardware Primitives
 * ============================================================================ */

ESP_IRAM_FN(esp_mmio_read32) uint32_t esp_mmio_read32(uint32_t addr) {
    return *(volatile uint32_t *)(uintptr_t)addr;
}

ESP_IRAM_FN(esp_mmio_write32) void esp_mmio_write32(uint32_t addr, uint32_t val) {
    *(volatile uint32_t *)(uintptr_t)addr = val;
}

ESP_IRAM_FN(esp_mmio_read16) uint16_t esp_mmio_read16(uint32_t addr) {
    return *(volatile uint16_t *)(uintptr_t)addr;
}

ESP_IRAM_FN(esp_mmio_write16) void esp_mmio_write16(uint32_t addr, uint16_t val) {
    *(volatile uint16_t *)(uintptr_t)addr = val;
}

ESP_IRAM_FN(esp_mmio_read8) uint8_t esp_mmio_read8(uint32_t addr) {
    return *(volatile uint8_t *)(uintptr_t)addr;
}

ESP_IRAM_FN(esp_mmio_write8) void esp_mmio_write8(uint32_t addr, uint8_t val) {
    *(volatile uint8_t *)(uintptr_t)addr = val;
}

/* ESP32-C6 HP Core Cycle Counter (CSR_PCCR_MACHINE = 0x7e2) */
ESP_IRAM_FN(esp_read_cycles) uint32_t esp_read_cycles(void) {
    uint32_t c;
    __asm__ volatile ("csrr %0, 0x7e2" : "=r"(c));
    return c;
}

ESP_IRAM_FN(esp_reset_cycles) void esp_reset_cycles(void) {
    __asm__ volatile ("csrw 0x7e2, zero" ::: "memory");
}

ESP_IRAM_FN(esp_fence) void esp_fence(void) {
    __asm__ volatile ("fence iorw, iorw" ::: "memory");
}

ESP_IRAM_FN(esp_fence_i) void esp_fence_i(void) {
    __asm__ volatile ("fence.i" ::: "memory");
}

ESP_IRAM_FN(esp_wfi) void esp_wfi(void) {
    __asm__ volatile ("wfi" ::: "memory");
}

/* Symmetric zero-instruction compiler optimization barriers (matching C++/Rust black_box) */
ESP_IRAM_FN(esp_black_box_u32) uint32_t esp_black_box_u32(uint32_t v) {
    __asm__ volatile ("" : "+r"(v) :: "memory");
    return v;
}

ESP_IRAM_FN(esp_black_box_u64) uint64_t esp_black_box_u64(uint64_t v) {
    uint32_t lo = (uint32_t)v;
    uint32_t hi = (uint32_t)(v >> 32);
    __asm__ volatile ("" : "+r"(lo), "+r"(hi) :: "memory");
    return ((uint64_t)hi << 32) | (uint64_t)lo;
}

ESP_IRAM_FN(esp_compiler_barrier) void esp_compiler_barrier(void) {
    __asm__ volatile ("" ::: "memory");
}

ESP_IRAM_FN(esp_systimer_ticks) uint64_t esp_systimer_ticks(void) {
    /* Trigger Unit0 value snapshot (bit 30 = UPDATE), wait for VALID (bit 29) */
    *(volatile uint32_t *)(uintptr_t)SYSTIMER_UNIT0_OP_REG = (1u << 30);
    while ((*(volatile uint32_t *)(uintptr_t)SYSTIMER_UNIT0_OP_REG & (1u << 29)) == 0u) {
    }
    uint32_t hi = *(volatile uint32_t *)(uintptr_t)SYSTIMER_UNIT0_VALUE_HI_REG;
    uint32_t lo = *(volatile uint32_t *)(uintptr_t)SYSTIMER_UNIT0_VALUE_LO_REG;
    return ((uint64_t)hi << 32) | (uint64_t)lo;
}

ESP_IRAM_FN(esp_systimer_ticks_lo) uint32_t esp_systimer_ticks_lo(void) {
    return (uint32_t)esp_systimer_ticks();
}

ESP_IRAM_FN(esp_icache_invalidate) void esp_icache_invalidate(void) {
    /* ESP32-C6 L1 shared cache is 32 KB with 32-byte lines (1024 lines).
     * Invalidate full Flash XIP window covering our benchmark code. */
    Cache_Invalidate_ICache_Items(0x42000000u, 0x40000u);
    __asm__ volatile ("fence.i" ::: "memory");
}

ESP_IRAM_FN(esp_delay_us) void esp_delay_us(uint32_t us) {
    ets_delay_us(us);
}

/* ============================================================================
 * Early Hardware Init (Cold Boot Path)
 * ============================================================================ */

ESP_IRAM_FN(esp_cpu_freq_mhz) uint32_t esp_cpu_freq_mhz(void) {
    uint32_t sysclk = *(volatile uint32_t *)(uintptr_t)PCR_SYSCLK_CONF_REG;
    uint32_t sel = (sysclk >> 16) & 3u;
    uint32_t cpuf = *(volatile uint32_t *)(uintptr_t)PCR_CPU_FREQ_CONF_REG;
    if (sel == 1u) {
        /* SPLL = 480 MHz, HS_DIV = 3 -> HPROOT = 160 MHz */
        uint32_t hs_div = (cpuf >> 8) & 0xFFu;
        uint32_t force120 = (cpuf >> 16) & 1u;
        if (hs_div == 0u && force120) return 120u;
        return 160u / (hs_div + 1u);
    }
    uint32_t ls_div = cpuf & 0xFFu;
    return 40u / (ls_div + 1u);
}

ESP_IRAM_FN(esp_early_hw_init) void esp_early_hw_init(void) {
    /* 1. Disable TIMG0 MWDT */
    *(volatile uint32_t *)(uintptr_t)TIMG0_WDTWPROTECT_REG = WDT_WKEY_VALUE;
    *(volatile uint32_t *)(uintptr_t)TIMG0_WDTCONFIG0_REG = 0u;
    *(volatile uint32_t *)(uintptr_t)TIMG0_WDTWPROTECT_REG = 0u;

    /* 2. Disable TIMG1 MWDT */
    *(volatile uint32_t *)(uintptr_t)TIMG1_WDTWPROTECT_REG = WDT_WKEY_VALUE;
    *(volatile uint32_t *)(uintptr_t)TIMG1_WDTCONFIG0_REG = 0u;
    *(volatile uint32_t *)(uintptr_t)TIMG1_WDTWPROTECT_REG = 0u;

    /* 3. Disable LP_WDT (RTC WDT) */
    *(volatile uint32_t *)(uintptr_t)LP_WDT_WPROTECT_REG = WDT_WKEY_VALUE;
    *(volatile uint32_t *)(uintptr_t)LP_WDT_CONFIG0_REG = 0u;
    *(volatile uint32_t *)(uintptr_t)LP_WDT_WPROTECT_REG = 0u;

    /* 4. Enable SWD auto-feed so Super Watchdog never resets us */
    *(volatile uint32_t *)(uintptr_t)LP_WDT_SWD_WPROTECT_REG = WDT_WKEY_VALUE;
    *(volatile uint32_t *)(uintptr_t)LP_WDT_SWD_CONFIG_REG |= (1u << 18);
    *(volatile uint32_t *)(uintptr_t)LP_WDT_SWD_WPROTECT_REG = 0u;

    /* 5. Boost HP CPU clock to full 160 MHz if SPLL is active (div = 1, AHB = 40 MHz) */
    uint32_t sysclk = *(volatile uint32_t *)(uintptr_t)PCR_SYSCLK_CONF_REG;
    if (((sysclk >> 16) & 3u) == 1u) {
        /* Set CPU_HS_DIV_NUM = 0 (160 MHz), clear force_120m */
        uint32_t cpuf = *(volatile uint32_t *)(uintptr_t)PCR_CPU_FREQ_CONF_REG;
        cpuf &= ~(0xFFu << 8);
        cpuf &= ~(1u << 16);
        *(volatile uint32_t *)(uintptr_t)PCR_CPU_FREQ_CONF_REG = cpuf;
        /* Keep AHB_HS_DIV_NUM = 3 (160/4 = 40 MHz max legal AHB clock) */
        uint32_t ahbf = *(volatile uint32_t *)(uintptr_t)PCR_AHB_FREQ_CONF_REG;
        ahbf = (ahbf & ~(0xFFu << 8)) | (3u << 8);
        *(volatile uint32_t *)(uintptr_t)PCR_AHB_FREQ_CONF_REG = ahbf;
    }
    ets_update_cpu_frequency(esp_cpu_freq_mhz());

    /* 6. Ensure SYSTIMER Unit0 is enabled (16 MHz fixed clock) */
    *(volatile uint32_t *)(uintptr_t)SYSTIMER_CONF_REG |= (1u << 30);

    /* 7. Enable ESP32-C6 HP Core hardware cycle counter:
     *    CSR_PCER_MACHINE (0x7e0) = 1 (count CPU cycles)
     *    CSR_PCMR_MACHINE (0x7e1) = 1 (enable counter)
     *    CSR_PCCR_MACHINE (0x7e2) = 0 (reset to 0) */
    __asm__ volatile (
        "csrw 0x7e0, %0\n"
        "csrw 0x7e1, %0\n"
        "csrw 0x7e2, zero\n"
        : : "r"(1u) : "memory"
    );
}

/* ============================================================================
 * Zero-Heap Console & Telemetry Output (Cold Path in Flash, per-fn GC sections)
 * ============================================================================ */

ESP_FLASH_FN(esp_uart_putc) void esp_uart_putc(uint8_t ch) {
    uart_tx_one_char(ch);
}

ESP_FLASH_FN(esp_uart_flush) void esp_uart_flush(void) {
    uart_tx_flush(0);
}

ESP_FLASH_FN(esp_uart_write) void esp_uart_write(const uint8_t *ptr, uint32_t len) {
    for (uint32_t i = 0; i < len; ++i) {
        uart_tx_one_char(ptr[i]);
    }
}

ESP_FLASH_FN(esp_uart_puts) void esp_uart_puts(const char *s) {
    while (*s) {
        uart_tx_one_char((uint8_t)*s++);
    }
}

ESP_FLASH_FN(esp_uart_print_u32) void esp_uart_print_u32(uint32_t val) {
    char buf[12];
    int n = 0;
    if (val == 0u) {
        uart_tx_one_char('0');
        return;
    }
    while (val > 0u) {
        buf[n++] = (char)('0' + (val % 10u));
        val /= 10u;
    }
    while (n > 0) {
        uart_tx_one_char((uint8_t)buf[--n]);
    }
}

ESP_FLASH_FN(esp_uart_print_hex32) void esp_uart_print_hex32(uint32_t val) {
    static const char HEX[17] = "0123456789abcdef";
    uart_tx_one_char('0');
    uart_tx_one_char('x');
    for (int shift = 28; shift >= 0; shift -= 4) {
        uart_tx_one_char((uint8_t)HEX[(val >> shift) & 0xFu]);
    }
}

#ifndef BENCH_OPT_LABEL
#define BENCH_OPT_LABEL "auto"
#endif

ESP_FLASH_FN(esp_bench_print_opt_label) void esp_bench_print_opt_label(void) {
    esp_uart_puts(BENCH_OPT_LABEL);
}

ESP_FLASH_FN(esp_bench_report) void esp_bench_report(const char *name, uint32_t cycles, uint32_t checksum) {
    esp_uart_puts("BENCH:");
    esp_uart_puts(name);
    esp_uart_putc(':');
    esp_uart_print_u32(cycles);
    esp_uart_putc(':');
    esp_uart_print_hex32(checksum);
    esp_uart_putc('\n');
    esp_uart_flush();
}

ESP_IRAM_FN(iram_trap_put_hex32) static void iram_trap_put_hex32(uint32_t val) {
    uart_tx_one_char('0');
    uart_tx_one_char('x');
    for (int shift = 28; shift >= 0; shift -= 4) {
        uint32_t nib = (val >> shift) & 0xFu;
        uint8_t ch = (uint8_t)(nib < 10u ? ('0' + nib) : ('a' + (nib - 10u)));
        uart_tx_one_char(ch);
    }
}

/* 100% IRAM + ROM CPU trap handler: zero Flash .rodata reads so faults during
 * cache-disabled or flash-write windows never double-fault on format strings. */
ESP_IRAM_FN(esp_on_cpu_trap) void esp_on_cpu_trap(uint32_t mcause, uint32_t mepc, uint32_t mtval) {
    uart_tx_one_char('\n');
    uart_tx_one_char('[');
    uart_tx_one_char('T');
    uart_tx_one_char('R');
    uart_tx_one_char('A');
    uart_tx_one_char('P');
    uart_tx_one_char(']');
    uart_tx_one_char(' ');
    uart_tx_one_char('c');
    uart_tx_one_char('=');
    iram_trap_put_hex32(mcause);
    uart_tx_one_char(' ');
    uart_tx_one_char('p');
    uart_tx_one_char('c');
    uart_tx_one_char('=');
    iram_trap_put_hex32(mepc);
    uart_tx_one_char(' ');
    uart_tx_one_char('v');
    uart_tx_one_char('=');
    iram_trap_put_hex32(mtval);
    uart_tx_one_char('\n');
    uart_tx_flush(0);
}
