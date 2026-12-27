/* ============================================================================
 * ESP32-C6 3-Way Embedded Benchmark Suite — Idiomatic C++20 Implementation
 *
 * Implements the 6 deterministic workloads defined in bench/workloads.md.
 * Compiled with Clang 23 (-std=c++20 -ffreestanding -fno-exceptions -fno-rtti)
 * for RV32IMAC (ESP32-C6, 160 MHz, 16 MB Flash XIP, 512 KB HP SRAM).
 * ============================================================================ */

#include <stdint.h>
#include <stddef.h>

#ifdef HOST_VERIFY
#include <stdio.h>
#define ESP_IRAM_ATTR
#define ESP_FLASH_ATTR
#define ESP_NOINLINE __attribute__((noinline))
static uint32_t esp_read_cycles(void) { return 0; }
static void esp_icache_invalidate(void) {}
static uint32_t esp_cpu_freq_mhz(void) { return 160; }
static void esp_uart_puts(const char *s) { fputs(s, stdout); }
static void esp_uart_putc(uint8_t c) { putchar(c); }
static void esp_uart_print_u32(uint32_t v) { printf("%u", v); }
static void esp_uart_flush(void) { fflush(stdout); }
static void esp_bench_report(const char *name, uint32_t cycles, uint32_t checksum) {
    printf("BENCH:%s:%u:0x%08x\n", name, cycles, checksum);
}
#else
#include "esp_rt.h"
#endif

#ifdef IRAM_HOT
#define BENCH_HOT ESP_IRAM_ATTR
#else
#define BENCH_HOT
#endif

#ifdef USE_RESTRICT
#define BENCH_RESTRICT __restrict__
#else
#define BENCH_RESTRICT
#endif

#ifndef BENCH_OPT_LABEL
#define BENCH_OPT_LABEL "O3"
#endif

namespace {

/* Minimal freestanding C++20 span<T> (identical ABI/semantics to std::span) */
template <typename T>
class span {
public:
    constexpr span(T* ptr, size_t count) noexcept : ptr_(ptr), len_(count) {}
    template <size_t N>
    constexpr span(T (&arr)[N]) noexcept : ptr_(arr), len_(N) {}

    constexpr T* data() const noexcept { return ptr_; }
    constexpr size_t size() const noexcept { return len_; }
    constexpr T& operator[](size_t i) const noexcept { return ptr_[i]; }
    constexpr T* begin() const noexcept { return ptr_; }
    constexpr T* end() const noexcept { return ptr_ + len_; }

private:
    T* ptr_;
    size_t len_;
};

constexpr inline uint32_t rotl32(uint32_t x, uint32_t r) noexcept {
    r &= 31u;
    return r ? ((x << r) | (x >> (32u - r))) : x;
}

constexpr inline uint32_t rotr32(uint32_t x, uint32_t r) noexcept {
    r &= 31u;
    return r ? ((x >> r) | (x << (32u - r))) : x;
}

template <typename T>
inline T black_box(T v) noexcept {
    __asm__ volatile ("" : "+r"(v) :: "memory");
    return v;
}

template <typename T>
inline span<T> black_box_span(T* ptr, size_t len) noexcept {
    return span<T>(black_box(ptr), black_box(len));
}

inline void compiler_barrier() noexcept {
    __asm__ volatile ("" ::: "memory");
}

/* ============================================================================
 * Static SRAM Benchmark Buffers (.dram0.bss, ~13.3 KB total)
 * ============================================================================ */
static uint8_t  g_buf_4k[4096];
static uint32_t g_crc_table[256];
static uint8_t  g_telem_buf[64 * 32];
static int32_t  g_fir_a[528];
static int32_t  g_fir_b[528];
static int32_t  g_fir_coeff[16];
static uint32_t g_sm_pkts[128 * 4];

/* ============================================================================
 * Deterministic Buffer Initializers (run before timing)
 * ============================================================================ */
static void init_buf_4k() noexcept {
    for (size_t i = 0; i < 4096; ++i) {
        g_buf_4k[i] = static_cast<uint8_t>((i * 37u + 13u) & 0xFFu);
    }
}

static void init_crc32_table() noexcept {
    for (uint32_t i = 0; i < 256u; ++i) {
        uint32_t c = i;
        for (int b = 0; b < 8; ++b) {
            c = (c & 1u) ? ((c >> 1) ^ 0xEDB88320u) : (c >> 1);
        }
        g_crc_table[i] = c;
    }
}

static inline void put_u16_le(uint8_t* p, uint16_t v) noexcept {
    p[0] = static_cast<uint8_t>(v & 0xFFu);
    p[1] = static_cast<uint8_t>((v >> 8) & 0xFFu);
}

static inline void put_u32_le(uint8_t* p, uint32_t v) noexcept {
    p[0] = static_cast<uint8_t>(v & 0xFFu);
    p[1] = static_cast<uint8_t>((v >> 8) & 0xFFu);
    p[2] = static_cast<uint8_t>((v >> 16) & 0xFFu);
    p[3] = static_cast<uint8_t>((v >> 24) & 0xFFu);
}

static void init_telemetry_buf() noexcept {
    for (uint32_t f = 0; f < 64u; ++f) {
        uint8_t* p = g_telem_buf + f * 32u;
        uint16_t magic = (f % 17u == 5u) ? 0xDEADu : 0xB10Du;
        uint16_t seq = (f % 23u == 11u) ? static_cast<uint16_t>(f - 2u)
                                        : static_cast<uint16_t>(f + 100u);
        int32_t temp_mc = (f % 29u == 19u) ? 200000
                                           : (-20000 + static_cast<int32_t>(f) * 1850);
        uint32_t pressure_pa = (f % 31u == 25u) ? 50000u : (95000u + f * 310u);
        uint16_t humidity = (f == 47u) ? 12000u
                                       : static_cast<uint16_t>((f * 137u + 2500u) % 10001u);
        uint16_t flags = static_cast<uint16_t>((f * 3u + 1u) & 0x0Fu);
        uint32_t ch0 = f * 0x1021u + 0x1111u;
        uint32_t ch1 = f * 0x2043u + 0x2222u;
        uint32_t ch2 = f * 0x3065u + 0x3333u;
        uint32_t ch3 = f * 0x4087u + 0x4444u;

        put_u16_le(p + 0, magic);
        put_u16_le(p + 2, seq);
        put_u32_le(p + 4, static_cast<uint32_t>(temp_mc));
        put_u32_le(p + 8, pressure_pa);
        put_u16_le(p + 12, humidity);
        put_u16_le(p + 14, flags);
        put_u32_le(p + 16, ch0);
        put_u32_le(p + 20, ch1);
        put_u32_le(p + 24, ch2);
        put_u32_le(p + 28, ch3);
    }
}

static void init_fir_bufs() noexcept {
    static constexpr int32_t kInitCoeff[16] = {
        384,  640, 1024, 1536, 2176, 2816, 3584, 4224,
       4224, 3584, 2816, 2176, 1536, 1024,  640,  384
    };
    for (size_t k = 0; k < 16u; ++k) {
        g_fir_coeff[k] = kInitCoeff[k];
    }
    for (int32_t i = 0; i < 528; ++i) {
        int32_t a = ((i * 197 + 41) % 32000) - 16000;
        int32_t b = ((i * 733 + 113) % 16000) - 8000;
        int32_t s = (a + b) >> 1;
        g_fir_a[i] = s;
        g_fir_b[i] = s;
    }
}

static void init_sm_packets() noexcept {
    uint32_t x = 0xC6B100D5u;
    for (size_t i = 0; i < 128 * 4; ++i) {
        x ^= (x << 13);
        x ^= (x >> 17);
        x ^= (x << 5);
        g_sm_pkts[i] = x;
    }
}

/* ============================================================================
 * Workload 1: crc32_slice
 * ============================================================================ */
ESP_NOINLINE BENCH_HOT
uint32_t crc32_compute(span<const uint8_t> data, span<const uint32_t> table, uint32_t init) noexcept {
    uint32_t crc = init;
    for (uint8_t b : data) {
        uint32_t idx = (crc ^ static_cast<uint32_t>(b)) & 0xFFu;
        crc = table[idx] ^ (crc >> 8);
    }
    return crc ^ 0xFFFFFFFFu;
}

static void bench_crc32_slice() noexcept {
    init_buf_4k();
    init_crc32_table();

    span<const uint8_t> data = black_box_span<const uint8_t>(g_buf_4k, 4096u);
    span<const uint32_t> table = black_box_span<const uint32_t>(g_crc_table, 256u);
    uint32_t state = black_box(0xFFFFFFFFu);
    uint32_t checksum = 0u;

    compiler_barrier();
    uint32_t t0 = esp_read_cycles();
    compiler_barrier();
    for (int iter = 0; iter < 10; ++iter) {
        uint32_t c = crc32_compute(data, table, state);
        checksum ^= c;
        state = c ^ 0xFFFFFFFFu;
    }
    compiler_barrier();
    uint32_t t1 = esp_read_cycles();
    compiler_barrier();

    checksum = black_box(checksum);
    esp_bench_report("crc32_slice", t1 - t0, checksum);
}

/* ============================================================================
 * Workload 2: telemetry_parse
 * ============================================================================ */
__attribute__((always_inline))
static inline uint32_t rd_u16_le(const uint8_t* p, size_t o) noexcept {
    return static_cast<uint32_t>(p[o]) | (static_cast<uint32_t>(p[o + 1]) << 8);
}

__attribute__((always_inline))
static inline uint32_t rd_u32_le(const uint8_t* p, size_t o) noexcept {
    return static_cast<uint32_t>(p[o]) |
           (static_cast<uint32_t>(p[o + 1]) << 8) |
           (static_cast<uint32_t>(p[o + 2]) << 16) |
           (static_cast<uint32_t>(p[o + 3]) << 24);
}

ESP_NOINLINE BENCH_HOT
uint32_t telemetry_parse_frames(span<const uint8_t> buf, size_t n_frames, uint32_t seed) noexcept {
    const size_t avail = buf.size() / 32u;
    const size_t count = (n_frames < avail) ? n_frames : avail;
    if (count == 0u) {
        return seed;
    }

    const uint8_t* p = buf.data();
    uint32_t digest = seed;
    uint32_t min_seq = 0u;
    uint32_t valid_count = 0u;

    for (size_t rem = count; rem != 0u; --rem, p += 32u) {
        if (rd_u16_le(p, 0u) == 0xB10Du) [[likely]] {
            const uint32_t seq = rd_u16_le(p, 2u);
            if (seq >= min_seq) [[likely]] {
                const uint32_t t_u = rd_u32_le(p, 4u) + 40000u;
                if (t_u <= 165000u) [[likely]] {
                    const uint32_t pressure_pa = rd_u32_le(p, 8u);
                    if ((pressure_pa - 80000u) <= 40000u) [[likely]] {
                        const uint32_t humidity = rd_u16_le(p, 12u);
                        if (humidity <= 10000u) [[likely]] {
                            min_seq = seq + 1u;
                            valid_count += 1u;

                            const uint32_t flags = rd_u16_le(p, 14u);
                            const uint32_t hdr_val = t_u * 17u + pressure_pa + humidity * 31u + flags * 257u + seq * 13u;

                            uint32_t sensor_mix = rd_u32_le(p, 16u) * 3u;
                            sensor_mix += rd_u32_le(p, 20u) * 5u;
                            sensor_mix += rd_u32_le(p, 24u) * 7u;
                            sensor_mix += rd_u32_le(p, 28u) * 11u;

                            const uint32_t frame_val = hdr_val ^ sensor_mix;
                            digest = rotl32(digest, 5u) + (frame_val ^ 0x9E3779B9u);
                        }
                    }
                }
            }
        }
    }

    return digest ^ (valid_count * 0x85EBCA6Bu);
}

static void bench_telemetry_parse() noexcept {
    init_telemetry_buf();

    span<const uint8_t> buf = black_box_span<const uint8_t>(g_telem_buf, 64u * 32u);
    size_t n_frames = black_box<size_t>(64u);
    uint32_t acc = black_box(0x12345678u);

    compiler_barrier();
    uint32_t t0 = esp_read_cycles();
    compiler_barrier();
    for (uint32_t iter = 0; iter < 20u; ++iter) {
        acc = telemetry_parse_frames(buf, n_frames, acc ^ iter);
    }
    compiler_barrier();
    uint32_t t1 = esp_read_cycles();
    compiler_barrier();

    acc = black_box(acc);
    esp_bench_report("telemetry_parse", t1 - t0, acc);
}

/* ============================================================================
 * Workload 3: dsp_fir_q15 (idiomatic C++ pointers without __restrict__)
 * ============================================================================ */
ESP_NOINLINE BENCH_HOT
void dsp_fir_q15_kernel(int32_t* BENCH_RESTRICT out, const int32_t* BENCH_RESTRICT inp, const int32_t* BENCH_RESTRICT coeff, size_t n) noexcept {
    int32_t* const out_end = out + n;
    for (; out != out_end; ++out, ++inp) {
        int32_t acc = 0;
        for (size_t k = 0; k < 16; ++k) {
            acc += inp[k] * coeff[k];
        }
        *out = acc >> 15;
    }
}

static void bench_dsp_fir_q15() noexcept {
    init_fir_bufs();

    int32_t* fir_a = black_box(g_fir_a);
    int32_t* fir_b = black_box(g_fir_b);
    const int32_t* coeff = black_box<const int32_t*>(g_fir_coeff);
    size_t n = black_box<size_t>(512u);

    compiler_barrier();
    uint32_t t0 = esp_read_cycles();
    compiler_barrier();
    for (int iter = 0; iter < 10; ++iter) {
        if ((iter & 1) == 0) {
            dsp_fir_q15_kernel(fir_b, fir_a, coeff, n);
        } else {
            dsp_fir_q15_kernel(fir_a, fir_b, coeff, n);
        }
    }
    compiler_barrier();
    uint32_t t1 = esp_read_cycles();
    compiler_barrier();

    uint32_t h = 0x811C9DC5u;
    for (size_t i = 0; i < 512u; ++i) {
        h = (h ^ static_cast<uint32_t>(fir_a[i])) * 0x01000193u;
    }
    h = black_box(h);
    esp_bench_report("dsp_fir_q15", t1 - t0, h);
}

/* ============================================================================
 * Workload 4: mmio_gpio_burst (10,000 alternating volatile GPIO W1TS/W1TC writes)
 * ============================================================================ */
ESP_NOINLINE BENCH_HOT
uint32_t mmio_gpio_burst_kernel(uint32_t pairs) noexcept {
#ifdef HOST_VERIFY
    volatile uint32_t dummy_ts = 0;
    volatile uint32_t dummy_tc = 0;
    volatile uint32_t* const w1ts = &dummy_ts;
    volatile uint32_t* const w1tc = &dummy_tc;
#else
    volatile uint32_t* const w1ts = reinterpret_cast<volatile uint32_t*>(0x60091008u);
    volatile uint32_t* const w1tc = reinterpret_cast<volatile uint32_t*>(0x6009100Cu);
#endif
    constexpr uint32_t mask = (1u << 2);
    uint32_t rem = pairs;
    while (rem != 0u) {
        --rem;
        *w1ts = mask;
        *w1tc = mask;
    }
    return (pairs * 2u) ^ 0x60091008u;
}

static void bench_mmio_gpio_burst() noexcept {
    uint32_t pairs = black_box(5000u);

    compiler_barrier();
    uint32_t t0 = esp_read_cycles();
    compiler_barrier();
    uint32_t checksum = mmio_gpio_burst_kernel(pairs);
    compiler_barrier();
    uint32_t t1 = esp_read_cycles();
    compiler_barrier();

    checksum = black_box(checksum);
    esp_bench_report("mmio_gpio_burst", t1 - t0, checksum);
}

/* ============================================================================
 * Workload 5: cold_flash_state_machine (4 distinct non-inlined stage kernels)
 * ============================================================================ */
ESP_NOINLINE BENCH_HOT
uint32_t sm_stage1_classify(uint32_t state, uint32_t w0, uint32_t w1, uint32_t w2, uint32_t w3) noexcept {
    uint32_t op = (w0 >> 4) & 0xFu;
    uint32_t s = state ^ w0;
    switch (op) {
        case 0: {
            uint32_t a = s + w1 * 0x9E3779B1u;
            uint32_t b = rotl32(a ^ w2, 7u);
            if (b & 1u) b = (b + (w3 >> 3)) ^ 0xA5A51234u;
            else        b = (b - (w3 << 2)) ^ 0x5A5A4321u;
            return (b * 0x85EBCA6Bu) ^ (b >> 13);
        }
        case 1: {
            uint32_t a = rotl32(s, 11u) ^ (w2 + 0x13579BDFu);
            uint32_t b = a * 0xC2B2AE35u;
            if (w1 & 0x80u) b = (b ^ rotl32(w3, 5u)) + (w1 & 0xFFu);
            else            b = (b + rotr32(w3, 9u)) ^ (w1 >> 8);
            return b ^ (b >> 16) ^ w0;
        }
        case 2: {
            uint32_t a = (s - w1) ^ (w2 * 0x27D4EB2Du);
            uint32_t b = rotl32(a, 13u) + rotl32(w3, 19u);
            if ((a ^ b) & 0x10u) b = b * 3u + 0x7F4A7C15u;
            else                 b = (b ^ 0x3C6EF372u) + (a >> 5);
            return b ^ (s >> 7);
        }
        case 3: {
            uint32_t a = (s ^ 0xDEADBEEFu) + (w1 >> 4);
            uint32_t b = (w2 ^ 0xCAFEBABEu) * 0x1B873593u;
            uint32_t c = rotl32(a ^ b, 9u);
            if (c < w3) return c + w3 * 5u + 0x11223344u;
            return (c - w3) ^ rotl32(w1, 15u);
        }
        case 4: {
            uint32_t a = (w0 + w1 + w2) ^ rotl32(s, 3u);
            uint32_t b = (a * 0x01000193u) ^ w3;
            uint32_t sub = w2 & 3u;
            if (sub == 0u)      b = rotl32(b + 0x55AA55AAu, 6u);
            else if (sub == 1u) b = rotr32(b ^ 0xAA55AA55u, 11u);
            else                b = b + (w0 >> 9) - (w1 >> 7);
            return b ^ (a >> 11);
        }
        case 5: {
            uint32_t a = rotr32(s ^ w3, 14u);
            uint32_t b = rotl32(a + w1 * 0xCC9E2D51u, 15u);
            uint32_t c = (b * 0x1B873593u) ^ w2;
            if (c & 0x400u) return c + rotl32(w0, 21u);
            return c ^ rotr32(w0, 7u) ^ 0x99887766u;
        }
        case 6: {
            uint32_t a = (s & 0xFFFF0000u) | (w1 & 0x0000FFFFu);
            uint32_t b = (w2 & 0xFFFF0000u) | (w3 & 0x0000FFFFu);
            uint32_t c = (a ^ b) * 0x45D9F3Bu;
            c = (c ^ (c >> 16)) * 0x45D9F3Bu;
            return c ^ (c >> 16) ^ s;
        }
        case 7: {
            uint32_t a = s ^ rotl32(w1, 4u) ^ rotr32(w2, 6u);
            uint32_t b = a + (w3 & 0x0FFF0FFFu);
            if (s & 0x80000000u) b = (b * 0x9E3779B9u) ^ (w0 << 3);
            else                 b = (b ^ 0x6A09E667u) + (w0 >> 3);
            return rotl32(b, 8u) - w1;
        }
        case 8: {
            uint32_t a = w1 ^ (w2 << 7) ^ (w3 >> 5);
            uint32_t b = s + a;
            b = (b ^ (b >> 15)) * 0x2C1B3C6Du;
            if (w3 & 4u) b = b + 0xBB67AE85u;
            else         b = b ^ 0x3C6EF372u;
            return b ^ (b >> 12);
        }
        case 9: {
            uint32_t a = s * 0x01000193u + w2;
            uint32_t b = rotl32(a ^ w3, 17u);
            uint32_t c = b - w1 * 7u;
            if (w0 & 0x200u) return c ^ (c >> 9) ^ 0x510E527Fu;
            return c + (c << 5) + 0x9B05688Cu;
        }
        case 10: {
            uint32_t a = (s >> 1) ^ (w1 << 1);
            uint32_t b = (w2 >> 2) ^ (w3 << 2);
            uint32_t c = rotl32(a + b, 12u);
            if (a > b) c = (c ^ 0x1F83D9ABu) + (w0 & 0xFFFFu);
            else       c = (c + 0x5BE0CD19u) ^ (w0 >> 16);
            return c * 0x27D4EB2Fu;
        }
        case 11: {
            uint32_t a = (s + 0x243F6A88u) ^ w1;
            uint32_t b = (w2 + 0x85A308D3u) ^ w3;
            uint32_t c = rotl32(a, 5u) ^ rotr32(b, 13u);
            if ((c & 7u) == 3u) return c + w0 * 13u + 0x13198A2Eu;
            return c ^ (w0 * 17u) ^ 0x03707344u;
        }
        case 12: {
            uint32_t a = (s ^ w2) * 0x94D049BBu;
            uint32_t b = rotr32(a + w1, 10u);
            if ((w1 ^ w3) & 0x40u) b = (b ^ (w3 << 4)) + 0xA4093822u;
            else                   b = (b - (w3 >> 4)) ^ 0x299F31D0u;
            return b ^ (a >> 14);
        }
        case 13: {
            uint32_t a = rotl32(s ^ 0x082EFA98u, 23u);
            uint32_t b = a + (w1 ^ w2) + w3;
            uint32_t c = b * 0xD6E8FEB9u;
            if (b & 0x100u) c = c ^ rotl32(w2, 11u);
            else            c = c + rotr32(w1, 11u);
            return c ^ (c >> 16);
        }
        case 14: {
            uint32_t a = s - (w2 >> 3) + (w3 << 3);
            uint32_t b = a ^ 0xEC4E6C89u;
            uint32_t c = rotl32(b, 19u) ^ (w1 * 0x45D9F3Bu);
            if (w2 & 0x20u) return (c + 0x452821E6u) ^ (w0 >> 2);
            return (c - 0x38D01377u) ^ (w0 << 2);
        }
        default: {
            uint32_t a = s ^ w1 ^ w2 ^ w3;
            uint32_t b = a * 0x85EBCA6Bu;
            b = (b ^ (b >> 13)) * 0xC2B2AE35u;
            if (w0 & 1u) b = b + rotl32(s, 7u);
            else         b = b - rotr32(s, 7u);
            return b ^ (b >> 16);
        }
    }
}

ESP_NOINLINE BENCH_HOT
uint32_t sm_stage2_cipher(uint32_t t1, uint32_t w1, uint32_t w2, uint32_t w3) noexcept {
    uint32_t a = t1 ^ 0x61707865u;
    uint32_t b = w1 ^ 0x3320646Eu;
    uint32_t c = w2 ^ 0x79622D32u;
    uint32_t d = w3 ^ 0x6B206574u;
    uint32_t mode = t1 & 7u;

    switch (mode) {
        case 0: {
            static constexpr uint32_t kRc[4] = {0x9E3779B9u, 0x7F4A7C15u, 0xF39CC060u, 0x5CEDC834u};
            for (int r = 0; r < 4; ++r) {
                a = a + b + kRc[r]; d = rotl32(d ^ a, 16u);
                c = c + d;          b = rotl32(b ^ c, 12u);
                a = a + b;          d = rotl32(d ^ a, 8u);
                c = c + d;          b = rotl32(b ^ c, 7u);
            }
            break;
        }
        case 1: {
            static constexpr uint32_t kRc[4] = {0x1082276Bu, 0xF3A27251u, 0xF86C6A11u, 0xD0C18E95u};
            for (int r = 0; r < 4; ++r) {
                a = (rotr32(a, 8u) + b) ^ kRc[r];
                b = rotl32(b, 3u) ^ a;
                c = (rotr32(c, 7u) + d) ^ a;
                d = rotl32(d, 2u) ^ c;
                a ^= (d >> 5);
                c += (b & 0xFFFFu);
            }
            break;
        }
        case 2: {
            uint32_t s = 0u;
            for (int r = 0; r < 4; ++r) {
                s += 0x9E3779B9u;
                a = a + (((b << 4) ^ (b >> 5)) + b) ^ (s + c);
                b = b + (((a << 4) ^ (a >> 5)) + a) ^ (s + d);
                c ^= rotl32(a, 11u);
                d -= rotr32(b, 9u);
            }
            break;
        }
        case 3: {
            static constexpr uint32_t kRc[4] = {0x9E377904u, 0x9E377903u, 0x9E377902u, 0x9E377901u};
            for (int r = 0; r < 4; ++r) {
                uint32_t x = rotl32(a, 24u);
                uint32_t y = rotl32(b, 9u);
                uint32_t z = c;
                c = x ^ (z << 1) ^ ((y & z) << 2);
                b = y ^ x ^ ((x | z) << 1);
                a = z ^ y ^ ((x & y) << 3);
                d = d + a + kRc[r];
                a ^= rotl32(d, 5u);
            }
            break;
        }
        case 4: {
            static constexpr uint32_t kRc[4] = {0xC3EFE9DBu, 0x44626B02u, 0x79E27C8Au, 0x78DF30ECu};
            for (int r = 0; r < 4; ++r) {
                uint32_t k = kRc[r];
                uint32_t n0 = rotl32((a ^ k) + (b ^ d), 9u);
                uint32_t n1 = rotr32((b ^ k) + (c ^ a), 5u);
                uint32_t n2 = rotr32((c ^ k) + (d ^ b), 3u);
                uint32_t n3 = a ^ n0 ^ n2;
                a = n0; b = n1; c = n2; d = n3;
            }
            break;
        }
        case 5: {
            static constexpr uint32_t kRc[4] = {0x85EBCA6Bu, 0xC2B2AE35u, 0x27D4EB2Du, 0x165667B1u};
            for (int r = 0; r < 4; ++r) {
                a = (a ^ (a >> 16)) * kRc[r];
                b = (b + rotl32(a, 13u)) ^ c;
                c = (c ^ (c >> 15)) * 0x045D9F3Bu;
                d = (d - rotr32(c, 7u)) ^ b;
            }
            break;
        }
        case 6: {
            static constexpr uint32_t kRc[4] = {0xA5A55A5Au, 0x3C3CC3C3u, 0x69699696u, 0xF0F00F0Fu};
            for (int r = 0; r < 4; ++r) {
                uint32_t f1 = (rotl32(a, 1u) & rotl32(a, 8u)) ^ rotl32(a, 2u);
                uint32_t na = b ^ f1 ^ kRc[r];
                uint32_t f2 = (rotl32(c, 1u) & rotl32(c, 8u)) ^ rotl32(c, 2u);
                uint32_t nc = d ^ f2 ^ na;
                b = a; a = na;
                d = c; c = nc;
            }
            break;
        }
        default: {
            static constexpr uint32_t kRc[4] = {0x6A09E667u, 0xBB67AE85u, 0x3C6EF372u, 0xA54FF53Au};
            for (int r = 0; r < 4; ++r) {
                b ^= rotl32(a + d + kRc[r], 7u);
                c ^= rotl32(b + a, 9u);
                d ^= rotl32(c + b, 13u);
                a ^= rotl32(d + c, 18u);
            }
            break;
        }
    }

    return (a + b) ^ (c - d) ^ rotl32(a ^ c, 11u);
}

ESP_NOINLINE BENCH_HOT
uint32_t sm_stage3_ecc_route(uint32_t t2, uint32_t w0, uint32_t w2, uint32_t w3) noexcept {
    uint32_t p0 = (t2 ^ (t2 >> 16)) & 0xFFFFu;
    uint32_t p1 = (p0 ^ (p0 >> 8)) & 0xFFu;
    uint32_t syn = (p1 ^ (p1 >> 4)) & 0xFu;
    uint32_t route = ((t2 >> 8) ^ syn) & 0xFu;
    uint32_t x = t2 ^ (syn * 0x01010101u);

    switch (route) {
        case 0: {
            uint32_t r = x + w0 * 5u;
            return rotl32(r, 4u) ^ w2 ^ 0x11112222u;
        }
        case 1: {
            uint32_t r = x - w2 * 9u;
            return rotr32(r, 6u) + (w3 & 0x00FFFFFFu);
        }
        case 2: {
            uint32_t r = (x ^ w3) * 0x1B873593u;
            if (w0 & 8u) r += 0x22223333u;
            return r ^ (r >> 13) ^ w2;
        }
        case 3: {
            uint32_t r = rotl32(x, 9u) + rotr32(w0, 5u);
            return r ^ (w2 * 0x45D9F3Bu) ^ w3;
        }
        case 4: {
            uint32_t r = x ^ (w2 >> 2) ^ (w3 << 5);
            if (x & 0x20u) r *= 0x9E3779B1u;
            else           r += 0x44445555u;
            return r ^ (w0 >> 11);
        }
        case 5: {
            uint32_t r = (x & 0xFF00FF00u) | (w2 & 0x00FF00FFu);
            uint32_t s = (w0 & 0x00FF00FFu) | (w3 & 0xFF00FF00u);
            return rotl32(r + s, 13u) ^ 0x55556666u;
        }
        case 6: {
            uint32_t r = x + w0 + w2 + w3;
            r = (r ^ (r >> 15)) * 0x85EBCA6Bu;
            return r ^ (r >> 11);
        }
        case 7: {
            uint32_t r = rotr32(x ^ 0x77778888u, 17u);
            if (r > w2) return r - w2 + rotl32(w3, 3u);
            return r + w2 - rotr32(w0, 3u);
        }
        case 8: {
            uint32_t r = (x * 7u) ^ (w0 * 11u) ^ (w2 * 13u);
            return r + (w3 >> 6) + 0x88889999u;
        }
        case 9: {
            uint32_t r = x ^ rotl32(w3, 14u);
            if (w2 & 0x100u) r = (r - w0) ^ 0x9999AAAAu;
            else             r = (r + w0) ^ 0xAAAA9999u;
            return rotl32(r, 7u);
        }
        case 10: {
            uint32_t r = (x >> 3) + (w0 >> 5) + (w2 >> 7) + (w3 >> 9);
            return (r * 0xC2B2AE35u) ^ x ^ 0xAAAABBBBu;
        }
        case 11: {
            uint32_t r = rotl32((x - w0) ^ (w2 + w3), 21u);
            return r ^ (r >> 10) ^ 0xBBBBCCCCu;
        }
        case 12: {
            uint32_t r = x ^ 0xCCCCDDDDu;
            if (w3 & 0x80u) r += w0 * 0x01000193u;
            else            r -= w2 * 0x01000193u;
            return rotr32(r, 12u) ^ w3;
        }
        case 13: {
            uint32_t r = rotl32(x ^ w0, 6u) + rotl32(w2 ^ w3, 18u);
            return (r * 0x27D4EB2Du) ^ (r >> 14);
        }
        case 14: {
            uint32_t r = (x ^ (x << 7)) + (w2 ^ (w3 >> 9));
            if (w0 & 2u) return r ^ 0xEEEEFFFFu;
            return r + 0x0F0F0F0Fu;
        }
        default: {
            uint32_t r = x + rotr32(w0 ^ w2 ^ w3, 8u);
            r = (r ^ (r >> 16)) * 0x45D9F3Bu;
            return r ^ (r >> 16) ^ 0xFEDCBA98u;
        }
    }
}

ESP_NOINLINE BENCH_HOT
uint32_t sm_stage4_compress_mac(uint32_t t3, uint32_t state, uint32_t w0, uint32_t w1) noexcept {
    uint32_t mode = ((t3 >> 12) ^ (state >> 20)) & 0xFu;
    uint32_t v0 = t3 ^ 0x736F6D65u;
    uint32_t v1 = state ^ 0x646F7261u;
    uint32_t v2 = w0 ^ 0x6C796765u;
    uint32_t v3 = w1 ^ 0x74656462u;

    for (int r = 0; r < 2; ++r) {
        v0 += v1;
        v1 = rotl32(v1, 5u) ^ v0;
        v0 = rotl32(v0, 16u);
        v2 += v3;
        v3 = rotl32(v3, 8u) ^ v2;
        v0 += v3;
        v3 = rotl32(v3, 13u) ^ v0;
        v2 += v1;
        v1 = rotl32(v1, 7u) ^ v2;
        v2 = rotl32(v2, 16u);
    }

    uint32_t mac = v0 ^ v1 ^ v2 ^ v3;
    switch (mode) {
        case 0: {
            uint32_t r = mac + t3 * 3u + 0x10203040u;
            return (r & 1u) ? (r ^ rotl32(w0, 5u)) : (r + rotr32(w1, 7u));
        }
        case 1: {
            uint32_t r = rotl32(mac, 3u) ^ (state - w0);
            return (w1 & 2u) ? (r * 0x85EBCA6Bu) : (r + (w0 >> 4));
        }
        case 2: {
            uint32_t r = (mac * 0x9E3779B9u) ^ (w1 >> 4);
            return (r < state) ? (r - t3) : (r ^ state ^ 0x20304050u);
        }
        case 3: {
            uint32_t r = rotr32(mac + w0, 9u) ^ 0x30405060u;
            return (t3 & 4u) ? (r + w1 * 7u) : (r ^ (w0 * 11u));
        }
        case 4: {
            uint32_t r = (mac ^ (mac >> 11)) + w1 * 5u;
            return (state & 8u) ? (rotl32(r, 9u) ^ state) : (rotr32(r, 11u) + t3);
        }
        case 5: {
            uint32_t r = rotl32(mac ^ w1, 13u) - t3;
            return (w0 & 16u) ? (r ^ (r >> 15) ^ 0x50607080u) : (r + (w1 << 3));
        }
        case 6: {
            uint32_t r = (mac + state) ^ rotl32(w0, 7u);
            return (mac & 32u) ? ((r * 0xC2B2AE35u) ^ (r >> 13)) : (r - w1);
        }
        case 7: {
            uint32_t r = ((mac ^ t3) * 0x85EBCA6Bu) ^ (mac >> 15);
            return (w1 & 64u) ? (r + rotl32(state, 6u)) : (r ^ rotr32(w0, 8u));
        }
        case 8: {
            uint32_t r = rotr32(mac, 5u) + (w0 & 0xFFFFu) - (w1 >> 16);
            return (t3 & 128u) ? (r ^ 0x8090A0B0u) : (r + t3 * 13u);
        }
        case 9: {
            uint32_t r = mac ^ rotl32(state, 19u) ^ 0x90A0B0C0u;
            return (w0 & 256u) ? ((r + w0) * 0x01000193u) : (r - (w1 >> 5));
        }
        case 10: {
            uint32_t r = ((mac - w1) * 0x1B873593u) ^ w0;
            return (state & 512u) ? (rotl32(r, 15u) + state) : (r ^ (t3 << 2));
        }
        case 11: {
            uint32_t r = rotl32(mac + t3, 11u) ^ state;
            return (r > w1) ? (r - w0 * 9u) : (r + w1 * 3u + 0xB0C0D0E0u);
        }
        case 12: {
            uint32_t r = (mac ^ (w0 << 3)) + (w1 >> 3) + 0xC0D0E0F0u;
            return (w1 & 1024u) ? ((r ^ (r >> 16)) * 0x45D9F3Bu) : (r ^ t3);
        }
        case 13: {
            uint32_t r = rotr32(mac ^ state, 14u) + t3 * 7u;
            return (mac & 2048u) ? (r + rotl32(w0 ^ w1, 10u)) : (r - state);
        }
        case 14: {
            uint32_t r = ((mac + w0 + w1) * 0x01000193u) ^ (t3 >> 6);
            return (t3 & 4096u) ? (r ^ rotr32(t3, 13u) ^ 0xE0F01020u) : (r + w0);
        }
        default: {
            uint32_t r = rotl32(mac, 17u) ^ rotr32(t3, 11u) ^ state;
            return (w0 & 8192u) ? ((r * 0x27D4EB2Du) ^ (r >> 12)) : (r + (w1 ^ t3));
        }
    }
}

ESP_NOINLINE BENCH_HOT
uint32_t run_sm_pass(span<const uint32_t> pkts, uint32_t state) noexcept {
    uint32_t s = state;
    for (size_t p = 0; p < 128u; ++p) {
        size_t base = p * 4u;
        uint32_t w0 = pkts[base + 0];
        uint32_t w1 = pkts[base + 1];
        uint32_t w2 = pkts[base + 2];
        uint32_t w3 = pkts[base + 3];
        uint32_t t1 = sm_stage1_classify(s, w0, w1, w2, w3);
        uint32_t t2 = sm_stage2_cipher(t1, w1, w2, w3);
        uint32_t t3 = sm_stage3_ecc_route(t2, w0, w2, w3);
        s = sm_stage4_compress_mac(t3, s, w0, w1);
    }
    return s;
}

static void bench_cold_flash_sm() noexcept {
    init_sm_packets();
    span<const uint32_t> pkts = black_box_span<const uint32_t>(g_sm_pkts, 128u * 4u);

    uint32_t seed_cold = black_box(0x2026C601u);
    esp_icache_invalidate();
    compiler_barrier();
    uint32_t tc0 = esp_read_cycles();
    compiler_barrier();
    uint32_t cold_res = run_sm_pass(pkts, seed_cold);
    compiler_barrier();
    uint32_t tc1 = esp_read_cycles();
    compiler_barrier();
    cold_res = black_box(cold_res);

    uint32_t warm_res = black_box(0x2026C601u);
    compiler_barrier();
    uint32_t tw0 = esp_read_cycles();
    compiler_barrier();
    for (int iter = 0; iter < 10; ++iter) {
        warm_res = run_sm_pass(pkts, warm_res);
    }
    compiler_barrier();
    uint32_t tw1 = esp_read_cycles();
    compiler_barrier();
    warm_res = black_box(warm_res);

    esp_bench_report("cold_flash_state_machine_cold", tc1 - tc0, cold_res);
    esp_bench_report("cold_flash_state_machine_warm", tw1 - tw0, warm_res);
}

/* ============================================================================
 * Workload 6: fnv1a_4k
 * ============================================================================ */
ESP_NOINLINE BENCH_HOT
uint32_t fnv1a_compute(span<const uint8_t> data, uint32_t init) noexcept {
    uint32_t h = init;
    for (uint8_t b : data) {
        h = (h ^ static_cast<uint32_t>(b)) * 0x01000193u;
    }
    return h;
}

static void bench_fnv1a_4k() noexcept {
    init_buf_4k();

    span<const uint8_t> data = black_box_span<const uint8_t>(g_buf_4k, 4096u);
    uint32_t h = black_box(0x811C9DC5u);

    compiler_barrier();
    uint32_t t0 = esp_read_cycles();
    compiler_barrier();
    for (uint32_t iter = 0; iter < 20u; ++iter) {
        h = fnv1a_compute(data, h ^ iter);
    }
    compiler_barrier();
    uint32_t t1 = esp_read_cycles();
    compiler_barrier();

    h = black_box(h);
    esp_bench_report("fnv1a_4k", t1 - t0, h);
}

} // namespace

extern "C" int esp_app_main(void) {
    esp_uart_puts("=== BENCH_START lang=cpp20 opt=" BENCH_OPT_LABEL " ===\n");
    esp_uart_puts("CPU_MHZ=");
    esp_uart_print_u32(esp_cpu_freq_mhz());
    esp_uart_putc('\n');
    esp_uart_flush();

    bench_crc32_slice();
    bench_telemetry_parse();
    bench_dsp_fir_q15();
    bench_mmio_gpio_burst();
    bench_cold_flash_sm();
    bench_fnv1a_4k();

    esp_uart_puts("=== BENCH_DONE ===\n");
    esp_uart_flush();
    return 0;
}

#ifdef HOST_VERIFY
int main(void) {
    return esp_app_main();
}
#endif
