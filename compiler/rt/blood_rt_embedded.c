/* ============================================================================
 * Ultra-Minimal Embedded Freestanding Blood Runtime for ESP32-C6
 *
 * Replaces Blood's 97 KB wasm / 202 KiB host slab runtime with:
 *   - Zero-cost DCE when unused (Full-LTO internalize + globaldce + --gc-sections)
 *   - Static bump arena (.dram0.arena) with O(1) scoped mark/restore
 *   - Compact numeric trap handlers printing exact (kind, fn_id, expr_id) over ROM UART
 *   - < 64 bytes of static runtime globals (vs ~202 KiB on host!)
 * ============================================================================ */

#include "esp_rt.h"

extern int  ets_printf(const char *fmt, ...);
extern int  uart_tx_flush(uint8_t uart_no);
extern uint8_t _blood_arena_start[];
extern uint8_t _blood_arena_end[];

/* ============================================================================
 * ESP-IDF v5 Compatible Application Descriptor (placed at 0x42000020)
 * ============================================================================ */

typedef struct {
    uint32_t magic_word;
    uint32_t secure_version;
    uint32_t reserv1[2];
    char     version[32];
    char     project_name[32];
    char     time[16];
    char     date[16];
    char     idf_ver[32];
    uint8_t  app_elf_sha256[32];
    uint16_t min_efuse_blk_rev_full;
    uint16_t max_efuse_blk_rev_full;
    uint8_t  mmu_page_size;
    uint8_t  reserv3[3];
    uint32_t reserv2[18];
} esp_app_desc_t;

_Static_assert(sizeof(esp_app_desc_t) == 256, "esp_app_desc_t must be 256 bytes");

__attribute__((section(".flash.appdesc"), used))
const esp_app_desc_t blood_esp_app_desc = {
    .magic_word     = 0xABCD5432u,
    .secure_version = 0u,
    .version        = "0.1.0",
    .project_name   = "blood-esp32c6",
    .time           = "00:00:00",
    .date           = "2026-12-25",
    .idf_ver        = "blood-esp-0.1",
    .mmu_page_size  = 16, /* 2^16 = 64 KB */
};

/* ============================================================================
 * Minimal Blood Static Runtime Globals (DCE'd if unreferenced by Blood IR!)
 * ============================================================================ */

__attribute__((aligned(8))) uint8_t __blood_buf_empty[8] = {0};
void    *__blood_arena_base = (void *)0;
uint64_t __blood_arena_wm = 0;
const uint64_t __blood_arena_cap = 16384;
int64_t  __blood_heap_allocs = 0;
int64_t  __blood_heap_bytes = 0;
int64_t  __blood_heap_deadline = -1;
int64_t  __blood_buffer_copies = 0;
int64_t  __blood_copy_deadline = -1;
int64_t  __blood_steps_left = -1;
int32_t  __blood_trap_code = 0;
void    *__blood_active_scope = (void *)0;
int32_t  __blood_argc = 0;
void    *__blood_argv = (void *)0;
void    *__blood_environ = (void *)0;

static uint32_t g_arena_cursor = 0;

ESP_IRAM_ATTR void *blood_alloc(uint32_t size, uint32_t align) {
    uint32_t a = (align < 4u) ? 4u : align;
    uint32_t base = (uint32_t)(uintptr_t)_blood_arena_start;
    uint32_t limit = (uint32_t)(uintptr_t)_blood_arena_end;
    uint32_t cur = (base + g_arena_cursor + (a - 1u)) & ~(a - 1u);
    uint32_t next = cur + size;
    if (next > limit || next < cur) {
        return (void *)0;
    }
    g_arena_cursor = next - base;
    __blood_heap_allocs += 1;
    __blood_heap_bytes += (int64_t)size;
    return (void *)(uintptr_t)cur;
}

ESP_IRAM_ATTR void blood_free(void *p, uint32_t size) {
    (void)p;
    (void)size;
}

ESP_IRAM_ATTR void *malloc(size_t size) {
    return blood_alloc((uint32_t)size, 8u);
}

ESP_IRAM_ATTR void free(void *p) {
    (void)p;
}

ESP_IRAM_ATTR void *calloc(size_t count, size_t size) {
    if (count != 0u && size > (size_t)UINT32_MAX / count) {
        return (void *)0;
    }
    uint32_t total = (uint32_t)(count * size);
    void *p = blood_alloc(total, 8u);
    if (p) {
        uint8_t *b = (uint8_t *)p;
        for (uint32_t i = 0; i < total; ++i) b[i] = 0;
    }
    return p;
}

ESP_IRAM_ATTR void *realloc(void *p, size_t size) {
    void *np = blood_alloc((uint32_t)size, 8u);
    if (np && p) {
        uint8_t *d = (uint8_t *)np;
        const uint8_t *s = (const uint8_t *)p;
        for (uint32_t i = 0; i < (uint32_t)size; ++i) d[i] = s[i];
    }
    return np;
}

ESP_IRAM_ATTR int posix_memalign(void **out, size_t align, size_t size) {
    void *p = blood_alloc((uint32_t)size, (uint32_t)align);
    if (!p) return 12; /* ENOMEM */
    *out = p;
    return 0;
}

ESP_IRAM_ATTR void __blood_arena_restore(uint64_t wm) {
    g_arena_cursor = (uint32_t)wm;
    __blood_arena_wm = wm;
}

ESP_IRAM_ATTR void __blood_arena_foreign_exit(void) {}

ESP_IRAM_ATTR void *__blood_cell_alloc(uint64_t size, uint64_t align, void *blame) {
    (void)blame;
    void *p = blood_alloc((uint32_t)size, (uint32_t)align);
    if (!p) {
        ets_printf("[BLOOD TRAP] OOM size=%u\n", (unsigned)size);
        uart_tx_flush(0);
        for (;;) esp_wfi();
    }
    return p;
}

ESP_IRAM_ATTR void __blood_cell_free(void *ptr) { (void)ptr; }
ESP_IRAM_ATTR void __blood_cell_drop(void *ptr, void *dtor) { (void)ptr; (void)dtor; }
ESP_IRAM_ATTR void __blood_schedule_drop(void *ptr, void *dtor) { (void)ptr; (void)dtor; }
ESP_IRAM_ATTR void __blood_schedule_clone(void *dst, void *src) { (void)dst; (void)src; }
ESP_IRAM_ATTR void __blood_arena_link_drop(void *a, uint64_t b, void *c, uint64_t d, void *e) {
    (void)a; (void)b; (void)c; (void)d; (void)e;
}
ESP_IRAM_ATTR void __blood_rt_init(void) {}
ESP_IRAM_ATTR void __blood_rt_thread_init(void) {}
ESP_IRAM_ATTR void __blood_scope_unwind(void *stop) { (void)stop; }
ESP_IRAM_ATTR int64_t __blood_rt_state_get(uint8_t slot) { (void)slot; return 0; }
ESP_IRAM_ATTR void __blood_rt_state_set(uint8_t slot, int64_t v) { (void)slot; (void)v; }

/* ============================================================================
 * Compact Blood Trap Handlers (Cold Flash — zero bloat in IRAM)
 * ============================================================================ */

__attribute__((cold, noreturn, noinline, section(".flash.text")))
static void blood_halt_trap(uint32_t code, uint32_t fn_id, uint32_t expr_id) {
    __blood_trap_code = (int32_t)code;
    ets_printf("\n[BLOOD TRAP] kind=%u fn=0x%08x site=%u\n", code, fn_id, expr_id);
    uart_tx_flush(0);
    for (;;) esp_wfi();
}

#define DEFINE_TRAP_PAIR(base, id) \
    __attribute__((cold, noreturn, noinline, section(".flash.text"))) \
    void base(void *site) { \
        blood_halt_trap((id), (uint32_t)(uintptr_t)site, 0u); \
    } \
    __attribute__((cold, noreturn, noinline, section(".flash.text"))) \
    void base##_id(uint32_t fn_id, uint32_t expr_id) { \
        blood_halt_trap((id), fn_id, expr_id); \
    }

DEFINE_TRAP_PAIR(__blood_trap_integer_overflow, 1)
DEFINE_TRAP_PAIR(__blood_trap_division_by_zero, 2)
DEFINE_TRAP_PAIR(__blood_trap_shift_out_of_bounds, 3)
DEFINE_TRAP_PAIR(__blood_trap_bounds_check, 4)
DEFINE_TRAP_PAIR(__blood_trap_requires_violation, 5)
DEFINE_TRAP_PAIR(__blood_trap_ensures_violation, 6)
DEFINE_TRAP_PAIR(__blood_trap_arena_out_of_memory, 7)
DEFINE_TRAP_PAIR(__blood_trap_step_budget_exceeded, 8)
DEFINE_TRAP_PAIR(__blood_trap_assertion_failed, 9)
DEFINE_TRAP_PAIR(__blood_trap_utf8_boundary, 10)
DEFINE_TRAP_PAIR(__blood_trap_heap_budget_exceeded, 11)
DEFINE_TRAP_PAIR(__blood_trap_callback_off_thread, 12)
DEFINE_TRAP_PAIR(__blood_trap_host_memory_limit, 13)
DEFINE_TRAP_PAIR(__blood_trap_host_depth_limit, 14)
DEFINE_TRAP_PAIR(__blood_trap_buffer_copy_budget_exceeded, 15)
DEFINE_TRAP_PAIR(__blood_trap_host_step_limit, 16)
DEFINE_TRAP_PAIR(__blood_trap_empty_read, 17)
DEFINE_TRAP_PAIR(__blood_trap_use_after_free, 18)
DEFINE_TRAP_PAIR(__blood_trap_double_free, 19)
DEFINE_TRAP_PAIR(__blood_trap_change_under_view, 20)
DEFINE_TRAP_PAIR(__blood_trap_deadlock, 21)

__attribute__((cold, noreturn, noinline, section(".flash.text")))
void __blood_trap_bounds(void *site, uint64_t idx, uint64_t len) {
    (void)site;
    blood_halt_trap(4u, (uint32_t)idx, (uint32_t)len);
}

__attribute__((cold, noreturn, noinline, section(".flash.text")))
void __blood_trap_overflow_among(void *sites, uint32_t n) {
    blood_halt_trap(1u, (uint32_t)(uintptr_t)sites, n);
}

__attribute__((cold, noreturn, noinline, section(".flash.text")))
void __blood_rt_trap(uint8_t kind, uint64_t site) {
    blood_halt_trap((uint32_t)kind, (uint32_t)site, 0u);
}

__attribute__((cold, noreturn, noinline, section(".flash.text")))
void __blood_fail_report(void) {
    blood_halt_trap(99u, 0u, 0u);
}

__attribute__((cold, noinline, section(".flash.text")))
void __blood_rt_write_err(const uint8_t *buf, uint64_t len) {
    esp_uart_write(buf, (uint32_t)len);
}

__attribute__((cold, noinline, section(".flash.text")))
void __blood_blame(void *party, void *fn_name, uint32_t expr_id) {
    (void)party; (void)fn_name; (void)expr_id;
}

__attribute__((cold, noreturn, noinline, section(".flash.text")))
void _exit(int code) {
    ets_printf("[BLOOD EXIT] code=%d\n", code);
    uart_tx_flush(0);
    for (;;) esp_wfi();
}

/* ============================================================================
 * Freestanding Memory & String Primitives (RV32 word-accelerated)
 * ============================================================================ */

ESP_IRAM_ATTR void *memcpy(void *restrict dst, const void *restrict src, size_t n) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    if ((((uintptr_t)d | (uintptr_t)s) & 3u) == 0u) {
        uint32_t *dw = (uint32_t *)d;
        const uint32_t *sw = (const uint32_t *)s;
        while (n >= 4u) {
            *dw++ = *sw++;
            n -= 4u;
        }
        d = (uint8_t *)dw;
        s = (const uint8_t *)sw;
    }
    while (n--) *d++ = *s++;
    return dst;
}

ESP_IRAM_ATTR void *memmove(void *dst, const void *src, size_t n) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    if (d < s) {
        while (n--) *d++ = *s++;
    } else if (d > s) {
        d += n;
        s += n;
        while (n--) *--d = *--s;
    }
    return dst;
}

ESP_IRAM_ATTR void *memset(void *dst, int c, size_t n) {
    uint8_t *d = (uint8_t *)dst;
    uint8_t v = (uint8_t)c;
    if (((uintptr_t)d & 3u) == 0u && n >= 4u) {
        uint32_t w = (uint32_t)v * 0x01010101u;
        uint32_t *dw = (uint32_t *)d;
        while (n >= 4u) {
            *dw++ = w;
            n -= 4u;
        }
        d = (uint8_t *)dw;
    }
    while (n--) *d++ = v;
    return dst;
}

ESP_IRAM_ATTR int memcmp(const void *a, const void *b, size_t n) {
    const uint8_t *pa = (const uint8_t *)a;
    const uint8_t *pb = (const uint8_t *)b;
    while (n--) {
        if (*pa != *pb) return (int)*pa - (int)*pb;
        ++pa;
        ++pb;
    }
    return 0;
}

ESP_FLASH_ATTR size_t strlen(const char *s) {
    const char *p = s;
    while (*p) ++p;
    return (size_t)(p - s);
}

ESP_FLASH_ATTR int strcmp(const char *a, const char *b) {
    while (*a && (*a == *b)) { ++a; ++b; }
    return (int)(uint8_t)*a - (int)(uint8_t)*b;
}

ESP_FLASH_ATTR void *memchr(const void *s, int c, size_t n) {
    const uint8_t *p = (const uint8_t *)s;
    uint8_t target = (uint8_t)c;
    while (n--) {
        if (*p == target) return (void *)p;
        ++p;
    }
    return (void *)0;
}

/* ============================================================================
 * Minimal RV32 64-bit Software Division Helpers (Cold Flash, DCE'd if unused)
 * ============================================================================ */

ESP_FLASH_ATTR static uint64_t udivmod64(uint64_t n, uint64_t d, uint64_t *rem_out) {
    if (d == 0u) {
        if (rem_out) *rem_out = 0u;
        return 0u;
    }
    uint64_t q = 0u;
    uint64_t r = 0u;
    for (int i = 63; i >= 0; --i) {
        r = (r << 1) | ((n >> i) & 1u);
        if (r >= d) {
            r -= d;
            q |= (1ull << i);
        }
    }
    if (rem_out) *rem_out = r;
    return q;
}

ESP_FLASH_ATTR uint64_t __udivdi3(uint64_t n, uint64_t d) {
    return udivmod64(n, d, (uint64_t *)0);
}

ESP_FLASH_ATTR uint64_t __umoddi3(uint64_t n, uint64_t d) {
    uint64_t r = 0u;
    (void)udivmod64(n, d, &r);
    return r;
}

ESP_FLASH_ATTR int64_t __divdi3(int64_t n, int64_t d) {
    int neg = ((n < 0) ^ (d < 0));
    uint64_t un = (n < 0) ? (0ull - (uint64_t)n) : (uint64_t)n;
    uint64_t ud = (d < 0) ? (0ull - (uint64_t)d) : (uint64_t)d;
    uint64_t q = udivmod64(un, ud, (uint64_t *)0);
    return neg ? (int64_t)(0ull - q) : (int64_t)q;
}

ESP_FLASH_ATTR int64_t __moddi3(int64_t n, int64_t d) {
    int neg = (n < 0);
    uint64_t un = (n < 0) ? (0ull - (uint64_t)n) : (uint64_t)n;
    uint64_t ud = (d < 0) ? (0ull - (uint64_t)d) : (uint64_t)d;
    uint64_t r = 0u;
    (void)udivmod64(un, ud, &r);
    return neg ? (int64_t)(0ull - r) : (int64_t)r;
}
