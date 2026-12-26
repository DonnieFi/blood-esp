/* ============================================================================
 * Crash-Safe, Power-Loss-Safe Bare-Metal ESP32-C6 QSPI Flash Store
 *
 * Double-buffered A/B wear-leveled storage in 32 KB dedicated flash region
 * safely above firmware (~600 KB) and below 4 MB:
 *   - Slot A: 0x3E0000 .. 0x3E3FFF (16 KB = 4 x 4096 B sectors, sectors 992..995)
 *   - Slot B: 0x3E4000 .. 0x3E7FFF (16 KB = 4 x 4096 B sectors, sectors 996..999)
 *   - Header: 16 bytes at slot base (written LAST for atomic commit)
 *   - Max payload: 16,368 bytes (16,384 - 16)
 *
 * XIP Safety:
 *   - Every function executing while ICache is suspended is placed in
 *     `.iram1.text.<fn>` with `noinline` (so --gc-sections drops unused flash
 *     routines while active routines never execute from XIP Flash or touch
 *     `.flash.rodata`).
 *   - Machine interrupts are disabled (`csrrci mstatus, 8`) before suspending
 *     ICache, and restored (`csrw mstatus`) after invalidating & resuming ICache.
 *   - Payload transfers copy through a 256-byte 4-byte-aligned DRAM stack buffer
 *     so ROM SPI Flash calls always receive 4-byte-aligned addresses/lengths.
 * ============================================================================ */

#include "wifi_rt.h"

#define FLASH_IRAM_FN(name)   __attribute__((section(".iram1.text." #name), noinline))

#define FLASH_SLOT_A_ADDR     0x3E0000u
#define FLASH_SLOT_B_ADDR     0x3E4000u
#define FLASH_SECTOR_SIZE     4096u
#define FLASH_SLOT_SECTORS    4u
#define FLASH_SLOT_SIZE       (FLASH_SLOT_SECTORS * FLASH_SECTOR_SIZE) /* 16384 B */
#define FLASH_HEADER_SIZE     16u
#define FLASH_MAX_PAYLOAD     (FLASH_SLOT_SIZE - FLASH_HEADER_SIZE)    /* 16368 B */
#define FLASH_SLOT_MAGIC      0x42435356u /* "BCSV" */

#define FLASH_CHUNK_BYTES     256u
#define FLASH_CHUNK_WORDS     (FLASH_CHUNK_BYTES / 4u) /* 64 x uint32_t */

#define FLASH_ERR_PARAM       (-1)
#define FLASH_ERR_TOO_LARGE   (-2)
#define FLASH_ERR_UNLOCK      (-3)
#define FLASH_ERR_ERASE       (-4)
#define FLASH_ERR_WRITE       (-5)
#define FLASH_ERR_COMMIT      (-6)

struct flash_slot_hdr {
    uint32_t magic;
    uint32_t seq;
    uint32_t len;
    uint32_t crc32;
};

_Static_assert(sizeof(struct flash_slot_hdr) == FLASH_HEADER_SIZE,
               "flash_slot_hdr must be 16 bytes");

/* ESP32-C6 Mask ROM cache & SPI Flash functions (linked via esp32c6.rom.ld) */
extern uint32_t Cache_Suspend_ICache(void);
extern void     Cache_Resume_ICache(uint32_t val);
extern void     Cache_Invalidate_ICache_All(void);
extern int      esp_rom_spiflash_unlock(void);
extern int      esp_rom_spiflash_erase_sector(uint32_t sec);
extern int      esp_rom_spiflash_write(uint32_t dest_addr, const uint32_t *src, int32_t len);
extern int      esp_rom_spiflash_read(uint32_t src_addr, uint32_t *dest, int32_t len);

/* Cached unlock state in DRAM (.dram0.bss) so WRSR is only issued once per boot */
static uint8_t g_flash_unlocked = 0u;

/* ============================================================================
 * Pure-C Standard IEEE CRC-32 (zero Flash rodata tables, IRAM-safe)
 * ============================================================================ */

FLASH_IRAM_FN(flash_crc32_update)
static uint32_t flash_crc32_update(uint32_t crc, const uint8_t *data, uint32_t len) {
    for (uint32_t i = 0u; i < len; ++i) {
        crc ^= (uint32_t)data[i];
        for (uint32_t b = 0u; b < 8u; ++b) {
            uint32_t mask = 0u - (crc & 1u);
            crc = (crc >> 1) ^ (0xEDB88320u & mask);
        }
    }
    return crc;
}

FLASH_IRAM_FN(flash_crc32)
static uint32_t flash_crc32(const uint8_t *data, uint32_t len) {
    return ~flash_crc32_update(0xFFFFFFFFu, data, len);
}

/* ============================================================================
 * XIP-Safe IRAM Wrappers Around ESP32-C6 Mask ROM SPI Flash Primitives
 * ============================================================================ */

FLASH_IRAM_FN(flash_xip_unlock)
static int flash_xip_unlock(void) {
    uint32_t mstatus;
    __asm__ volatile ("csrrci %0, mstatus, 8" : "=r"(mstatus) :: "memory");
    uint32_t autoload = Cache_Suspend_ICache();
    int rc = esp_rom_spiflash_unlock();
    Cache_Invalidate_ICache_All();
    Cache_Resume_ICache(autoload);
    __asm__ volatile ("fence.i" ::: "memory");
    __asm__ volatile ("csrw mstatus, %0" :: "r"(mstatus) : "memory");
    return rc;
}

FLASH_IRAM_FN(flash_xip_erase_sector)
static int flash_xip_erase_sector(uint32_t sec) {
    uint32_t mstatus;
    __asm__ volatile ("csrrci %0, mstatus, 8" : "=r"(mstatus) :: "memory");
    uint32_t autoload = Cache_Suspend_ICache();
    int rc = esp_rom_spiflash_erase_sector(sec);
    Cache_Invalidate_ICache_All();
    Cache_Resume_ICache(autoload);
    __asm__ volatile ("fence.i" ::: "memory");
    __asm__ volatile ("csrw mstatus, %0" :: "r"(mstatus) : "memory");
    return rc;
}

FLASH_IRAM_FN(flash_xip_write_aligned)
static int flash_xip_write_aligned(uint32_t dest_addr, const uint32_t *src, int32_t len) {
    uint32_t mstatus;
    __asm__ volatile ("csrrci %0, mstatus, 8" : "=r"(mstatus) :: "memory");
    uint32_t autoload = Cache_Suspend_ICache();
    int rc = esp_rom_spiflash_write(dest_addr, src, len);
    Cache_Invalidate_ICache_All();
    Cache_Resume_ICache(autoload);
    __asm__ volatile ("fence.i" ::: "memory");
    __asm__ volatile ("csrw mstatus, %0" :: "r"(mstatus) : "memory");
    return rc;
}

FLASH_IRAM_FN(flash_xip_read_aligned)
static int flash_xip_read_aligned(uint32_t src_addr, uint32_t *dest, int32_t len) {
    uint32_t mstatus;
    __asm__ volatile ("csrrci %0, mstatus, 8" : "=r"(mstatus) :: "memory");
    uint32_t autoload = Cache_Suspend_ICache();
    int rc = esp_rom_spiflash_read(src_addr, dest, len);
    Cache_Invalidate_ICache_All();
    Cache_Resume_ICache(autoload);
    __asm__ volatile ("fence.i" ::: "memory");
    __asm__ volatile ("csrw mstatus, %0" :: "r"(mstatus) : "memory");
    return rc;
}

FLASH_IRAM_FN(flash_ensure_unlocked)
static int flash_ensure_unlocked(void) {
    if (g_flash_unlocked != 0u) {
        return 0;
    }
    int rc = flash_xip_unlock();
    if (rc == 0) {
        g_flash_unlocked = 1u;
    }
    return rc;
}

/* ============================================================================
 * Slot Header Inspection & Streaming Payload Verification
 * ============================================================================ */

/* Returns 1 if header passes magic/seq/len checks, 0 if blank/invalid, -1 on I/O error. */
FLASH_IRAM_FN(flash_read_hdr)
static int flash_read_hdr(uint32_t slot_base, struct flash_slot_hdr *hdr_out) {
    uint32_t words[4];
    int rc = flash_xip_read_aligned(slot_base, words, (int32_t)sizeof(words));
    if (rc != 0) {
        return -1;
    }
    hdr_out->magic = words[0];
    hdr_out->seq   = words[1];
    hdr_out->len   = words[2];
    hdr_out->crc32 = words[3];

    if (hdr_out->magic != FLASH_SLOT_MAGIC) {
        return 0;
    }
    if (hdr_out->seq == 0u || hdr_out->seq == 0xFFFFFFFFu) {
        return 0;
    }
    if (hdr_out->len > FLASH_MAX_PAYLOAD) {
        return 0;
    }
    return 1;
}

/* Reads payload in 256-byte DRAM-aligned chunks, checks CRC-32, and optionally copies into dst.
 * Returns 1 if CRC matches, 0 if CRC mismatch, -1 on SPI read error. */
FLASH_IRAM_FN(flash_read_and_verify_payload)
static int flash_read_and_verify_payload(
    uint32_t slot_base,
    const struct flash_slot_hdr *hdr,
    uint8_t *dst
) {
    uint32_t chunk_buf[FLASH_CHUNK_WORDS];
    uint32_t crc = 0xFFFFFFFFu;
    uint32_t off = 0u;
    uint32_t rem = hdr->len;

    while (rem > 0u) {
        uint32_t chunk = (rem > FLASH_CHUNK_BYTES) ? FLASH_CHUNK_BYTES : rem;
        uint32_t read_len = (chunk + 3u) & ~3u;
        int rc = flash_xip_read_aligned(
            slot_base + FLASH_HEADER_SIZE + off,
            chunk_buf,
            (int32_t)read_len
        );
        if (rc != 0) {
            return -1;
        }
        const uint8_t *src_bytes = (const uint8_t *)chunk_buf;
        crc = flash_crc32_update(crc, src_bytes, chunk);
        if (dst != (uint8_t *)0) {
            for (uint32_t i = 0u; i < chunk; ++i) {
                dst[off + i] = src_bytes[i];
            }
        }
        off += chunk;
        rem -= chunk;
    }

    return ((~crc) == hdr->crc32) ? 1 : 0;
}

/* ============================================================================
 * Public C API (wifi_flash_* and esp_flash_*)
 * ============================================================================ */

FLASH_IRAM_FN(wifi_flash_save)
int32_t wifi_flash_save(const uint8_t *data, uint32_t len) {
    if (len > FLASH_MAX_PAYLOAD) {
        return FLASH_ERR_TOO_LARGE;
    }
    if (len > 0u && data == (const uint8_t *)0) {
        return FLASH_ERR_PARAM;
    }

    /* Compute CRC-32 over caller's buffer before suspending ICache / touching Flash */
    uint32_t payload_crc = (len > 0u) ? flash_crc32(data, len) : 0u;

    /* Inspect & CRC-verify both slots so we never overwrite the only intact save */
    struct flash_slot_hdr hdr_a;
    struct flash_slot_hdr hdr_b;
    int a_ok = (flash_read_hdr(FLASH_SLOT_A_ADDR, &hdr_a) == 1)
               && (flash_read_and_verify_payload(FLASH_SLOT_A_ADDR, &hdr_a, (uint8_t *)0) == 1);
    int b_ok = (flash_read_hdr(FLASH_SLOT_B_ADDR, &hdr_b) == 1)
               && (flash_read_and_verify_payload(FLASH_SLOT_B_ADDR, &hdr_b, (uint8_t *)0) == 1);

    uint32_t target_base;
    uint32_t max_valid_seq;

    if (a_ok && b_ok) {
        if (hdr_a.seq >= hdr_b.seq) {
            target_base = FLASH_SLOT_B_ADDR;
            max_valid_seq = hdr_a.seq;
        } else {
            target_base = FLASH_SLOT_A_ADDR;
            max_valid_seq = hdr_b.seq;
        }
    } else if (a_ok) {
        target_base = FLASH_SLOT_B_ADDR;
        max_valid_seq = hdr_a.seq;
    } else if (b_ok) {
        target_base = FLASH_SLOT_A_ADDR;
        max_valid_seq = hdr_b.seq;
    } else {
        target_base = FLASH_SLOT_A_ADDR;
        max_valid_seq = 0u;
    }

    uint32_t new_seq = max_valid_seq + 1u;
    if (new_seq == 0u || new_seq == 0xFFFFFFFFu) {
        new_seq = 1u;
    }

    if (flash_ensure_unlocked() != 0) {
        return FLASH_ERR_UNLOCK;
    }

    /* Erase only the 4 KB sectors actually needed for header + padded payload (1..4) */
    uint32_t padded_total = FLASH_HEADER_SIZE + ((len + 3u) & ~3u);
    uint32_t sectors_needed = (padded_total + FLASH_SECTOR_SIZE - 1u) / FLASH_SECTOR_SIZE;
    if (sectors_needed == 0u) {
        sectors_needed = 1u;
    }
    if (sectors_needed > FLASH_SLOT_SECTORS) {
        sectors_needed = FLASH_SLOT_SECTORS;
    }
    uint32_t first_sector = target_base / FLASH_SECTOR_SIZE;
    for (uint32_t s = 0u; s < sectors_needed; ++s) {
        if (flash_xip_erase_sector(first_sector + s) != 0) {
            g_flash_unlocked = 0u;
            return FLASH_ERR_ERASE;
        }
    }

    /* Write payload starting at slot_base + 16 in aligned, page-bounded <=256B chunks */
    uint32_t chunk_buf[FLASH_CHUNK_WORDS];
    uint32_t off = 0u;
    uint32_t rem = len;
    while (rem > 0u) {
        uint32_t dest_addr = target_base + FLASH_HEADER_SIZE + off;
        uint32_t page_rem = FLASH_CHUNK_BYTES - (dest_addr & (FLASH_CHUNK_BYTES - 1u));
        uint32_t chunk = (rem < page_rem) ? rem : page_rem;
        uint32_t write_len = (chunk + 3u) & ~3u;

        uint8_t *dst_bytes = (uint8_t *)chunk_buf;
        for (uint32_t i = 0u; i < chunk; ++i) {
            dst_bytes[i] = data[off + i];
        }
        for (uint32_t i = chunk; i < write_len; ++i) {
            dst_bytes[i] = 0xFFu;
        }

        if (flash_xip_write_aligned(dest_addr, chunk_buf, (int32_t)write_len) != 0) {
            g_flash_unlocked = 0u;
            return FLASH_ERR_WRITE;
        }
        off += chunk;
        rem -= chunk;
    }

    /* Atomic commit: write 16-byte header at slot_base LAST */
    uint32_t hdr_words[4];
    hdr_words[0] = FLASH_SLOT_MAGIC;
    hdr_words[1] = new_seq;
    hdr_words[2] = len;
    hdr_words[3] = payload_crc;
    if (flash_xip_write_aligned(target_base, hdr_words, (int32_t)sizeof(hdr_words)) != 0) {
        g_flash_unlocked = 0u;
        return FLASH_ERR_COMMIT;
    }

    return 0;
}

FLASH_IRAM_FN(wifi_flash_load)
int32_t wifi_flash_load(uint8_t *dst, uint32_t max_len) {
    if (max_len > 0u && dst == (uint8_t *)0) {
        return FLASH_ERR_PARAM;
    }

    struct flash_slot_hdr hdr_a;
    struct flash_slot_hdr hdr_b;
    int a_hdr = flash_read_hdr(FLASH_SLOT_A_ADDR, &hdr_a);
    int b_hdr = flash_read_hdr(FLASH_SLOT_B_ADDR, &hdr_b);

    uint32_t bases[2];
    struct flash_slot_hdr hdrs[2];
    uint32_t count = 0u;

    if (a_hdr == 1 && b_hdr == 1) {
        if (hdr_a.seq >= hdr_b.seq) {
            bases[0] = FLASH_SLOT_A_ADDR; hdrs[0] = hdr_a;
            bases[1] = FLASH_SLOT_B_ADDR; hdrs[1] = hdr_b;
        } else {
            bases[0] = FLASH_SLOT_B_ADDR; hdrs[0] = hdr_b;
            bases[1] = FLASH_SLOT_A_ADDR; hdrs[1] = hdr_a;
        }
        count = 2u;
    } else if (a_hdr == 1) {
        bases[0] = FLASH_SLOT_A_ADDR; hdrs[0] = hdr_a;
        count = 1u;
    } else if (b_hdr == 1) {
        bases[0] = FLASH_SLOT_B_ADDR; hdrs[0] = hdr_b;
        count = 1u;
    }

    for (uint32_t idx = 0u; idx < count; ++idx) {
        if (hdrs[idx].len > max_len) {
            /* Report buffer-too-small only if this slot is genuinely valid */
            if (flash_read_and_verify_payload(bases[idx], &hdrs[idx], (uint8_t *)0) == 1) {
                return FLASH_ERR_TOO_LARGE;
            }
            continue;
        }
        if (flash_read_and_verify_payload(bases[idx], &hdrs[idx], dst) == 1) {
            return (int32_t)hdrs[idx].len;
        }
    }

    return 0;
}

FLASH_IRAM_FN(wifi_flash_erase)
int32_t wifi_flash_erase(void) {
    if (flash_ensure_unlocked() != 0) {
        return FLASH_ERR_UNLOCK;
    }
    if (flash_xip_erase_sector(FLASH_SLOT_A_ADDR / FLASH_SECTOR_SIZE) != 0) {
        g_flash_unlocked = 0u;
        return FLASH_ERR_ERASE;
    }
    if (flash_xip_erase_sector(FLASH_SLOT_B_ADDR / FLASH_SECTOR_SIZE) != 0) {
        g_flash_unlocked = 0u;
        return FLASH_ERR_ERASE;
    }
    return 0;
}

FLASH_IRAM_FN(esp_flash_save)
int32_t esp_flash_save(const uint8_t *data, uint32_t len) {
    return wifi_flash_save(data, len);
}

FLASH_IRAM_FN(esp_flash_load)
int32_t esp_flash_load(uint8_t *dst, uint32_t max_len) {
    return wifi_flash_load(dst, max_len);
}

FLASH_IRAM_FN(esp_flash_erase)
int32_t esp_flash_erase(void) {
    return wifi_flash_erase();
}
