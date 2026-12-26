/* Host unit tests for blood_rt_embedded.c allocator, alignment, and scoped arena invariants. */
#include <assert.h>
#include <errno.h>
#include <stdalign.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

/* Provide 8 KB heap (aligned to 16 KB so align=8192/16384 OOM is deterministic) and arena */
__attribute__((aligned(16384))) static uint8_t g_test_heap[8192];
__attribute__((aligned(16)))    static uint8_t g_test_arena[8192];

/* Aliased symbols matching linker script exports */
uint8_t _blood_heap_start[8192] __attribute__((aligned(16)));
uint8_t *_blood_heap_end_ptr = _blood_heap_start + sizeof(_blood_heap_start);

/* Include runtime implementation with aliased pool boundaries */
static uint32_t g_trap_count = 0;
static uint32_t g_last_trap_code = 0;

void blood_host_on_trap(uint32_t code, uint32_t fn_id, uint32_t expr_id) {
    (void)fn_id;
    (void)expr_id;
    g_trap_count += 1;
    g_last_trap_code = code;
}

/* Provide exact symbol names expected by blood_rt_embedded.c via section-free macros */
#define _blood_heap_start  g_test_heap
#define _blood_heap_end    (g_test_heap + sizeof(g_test_heap))
#define _blood_arena_start g_test_arena
#define _blood_arena_end   (g_test_arena + sizeof(g_test_arena))

/* Avoid clashing with host libc malloc/free/calloc/realloc/posix_memalign/memcpy/etc. */
#define malloc         rt_malloc
#define free           rt_free
#define calloc         rt_calloc
#define realloc        rt_realloc
#define posix_memalign rt_posix_memalign
#define memcpy         rt_memcpy
#define memmove        rt_memmove
#define memset         rt_memset
#define memcmp         rt_memcmp

#define BLOOD_RT_HOST_TEST 1
#include "blood_rt_embedded.c"

#undef malloc
#undef free
#undef calloc
#undef realloc
#undef posix_memalign
#undef memcpy
#undef memmove
#undef memset
#undef memcmp

int main(void) {
    /* 1. Consecutive mallocs satisfy >= 16-byte alignment (and max_align_t) */
    blood_rt_host_reset();
    size_t sizes[] = { 1, 3, 7, 8, 15, 16, 17, 0, 0, 33, 64 };
    void *prev = NULL;
    for (size_t i = 0; i < sizeof(sizes) / sizeof(sizes[0]); ++i) {
        void *p = rt_malloc(sizes[i]);
        assert(p != NULL);
        assert(((uintptr_t)p % 16u) == 0u);
        assert(((uintptr_t)p % _Alignof(max_align_t)) == 0u);
        assert(p != prev);
        prev = p;
    }

    /* 2. calloc zero-initializes, aligns to 16 bytes, and rejects overflow */
    blood_rt_host_reset();
    memset(g_test_heap, 0xAA, sizeof(g_test_heap));
    uint8_t *z = (uint8_t *)rt_calloc(32, 4);
    assert(z != NULL);
    assert(((uintptr_t)z % 16u) == 0u);
    for (size_t i = 0; i < 128; ++i) {
        assert(z[i] == 0);
    }
    assert(rt_calloc(0x100000u, 0x100000u) == NULL);

    /* 3. realloc grow, shrink, NULL, size=0, min(old, new) copy, 16-byte alignment */
    blood_rt_host_reset();
    uint8_t *r0 = (uint8_t *)rt_realloc(NULL, 12);
    assert(r0 != NULL && ((uintptr_t)r0 % 16u) == 0u);
    for (uint8_t i = 0; i < 12; ++i) r0[i] = (uint8_t)(0x40u + i);

    uint8_t *r1 = (uint8_t *)rt_realloc(r0, 40);
    assert(r1 != NULL && ((uintptr_t)r1 % 16u) == 0u);
    for (uint8_t i = 0; i < 12; ++i) assert(r1[i] == (uint8_t)(0x40u + i));
    for (uint8_t i = 12; i < 40; ++i) r1[i] = (uint8_t)(0x80u + i);

    uint8_t *r2 = (uint8_t *)rt_realloc(r1, 8);
    assert(r2 != NULL && ((uintptr_t)r2 % 16u) == 0u);
    for (uint8_t i = 0; i < 8; ++i) assert(r2[i] == (uint8_t)(0x40u + i));
    assert(rt_realloc(r2, 0) == NULL);

    /* 4. posix_memalign: EINVAL for invalid alignment, ENOMEM for valid large align */
    blood_rt_host_reset();
    void *out = (void *)0x1234;
    assert(rt_posix_memalign(NULL, 16, 8) == 22);
    assert(rt_posix_memalign(&out, 3, 8) == 22);
    assert(rt_posix_memalign(&out, 12, 8) == 22);
    assert(rt_posix_memalign(&out, 2, 8) == 22);
    assert(rt_posix_memalign(&out, 8192, 1) == 12); /* valid power-of-2 -> ENOMEM, not EINVAL */
    assert(rt_posix_memalign(&out, 16384, 1) == 12);
    assert(rt_posix_memalign(&out, 64, 32) == 0);
    assert(((uintptr_t)out % 64u) == 0u);
    assert(rt_posix_memalign(&out, 256, 32) == 0);
    assert(((uintptr_t)out % 256u) == 0u);

    /* 5. Scoped arena watermark restore never clobbers persistent heap and traps on invalid rewind */
    blood_rt_host_reset();
    uint8_t *persist = (uint8_t *)rt_malloc(32);
    assert(persist != NULL);
    memset(persist, 0x5A, 32);
    uintptr_t heap_before = g_heap_cursor;

    __blood_arena_wm = 128;
    __blood_arena_restore(32);
    assert(__blood_arena_wm == 32);
    assert(g_heap_cursor == heap_before);
    for (size_t i = 0; i < 32; ++i) assert(persist[i] == 0x5A);

    g_trap_count = 0;
    __blood_arena_restore(64); /* > wm -> must trap */
    assert(g_trap_count == 1 && g_last_trap_code == 7u);

    g_trap_count = 0;
    __blood_arena_drops = (void *)0x1;
    __blood_arena_restore(0); /* non-null drop list -> must trap loudly */
    assert(g_trap_count == 1 && g_last_trap_code == 98u);

    printf("OK: all blood_rt_embedded host unit tests passed\n");
    return 0;
}
