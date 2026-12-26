/* ============================================================================
 * ESP32-C6 (RV32IMAC) Linker Script for blood-esp
 *
 * Memory Map (ESP32-C6 QFN40, 512 KB HP SRAM, 16 MB QSPI Flash XIP):
 *   - 0x42000020 .. 0x423FFFFF : Flash XIP (DROM .flash.appdesc/.flash.rodata + IROM .flash.text)
 *   - 0x40800000 .. 0x4086E000 : HP SRAM (Zero-wait-state IRAM + DRAM + Static Arena + Stack)
 *     (0x4086E610+ is reserved for ROM bootloader BSS/stack during boot)
 * ============================================================================ */

ENTRY(_start)

MEMORY
{
    /* Unified Flash XIP mapped via shared I/D MMU cache (0x20 header offset) */
    flash_seg (RX) : ORIGIN = 0x42000020, LENGTH = 0x00400000 - 0x20

    /* Unified HP SRAM: zero-wait-state IRAM + DRAM + stack (440 KB usable) */
    sram_seg (RWX) : ORIGIN = 0x40800000, LENGTH = 0x0006E000
}

/* Official ESP32-C6 ROM API symbols (verified from esp32c6.rom.ld) */
PROVIDE(ets_printf                     = 0x40000028);
PROVIDE(ets_delay_us                   = 0x40000040);
PROVIDE(ets_update_cpu_frequency       = 0x40000048);
PROVIDE(uart_tx_one_char               = 0x40000058);
PROVIDE(uart_tx_one_char2              = 0x4000005c);
PROVIDE(uart_tx_flush                  = 0x40000074);
PROVIDE(rtc_get_reset_reason           = 0x40000018);
PROVIDE(Cache_Invalidate_ICache_Items  = 0x40000640);
PROVIDE(Cache_Invalidate_Addr          = 0x40000648);
PROVIDE(Cache_Invalidate_ICache_All    = 0x4000064c);

SECTIONS
{
    /* 1. DROM: esp_app_desc_t MUST sit at 0x42000020 (file offset 0x20 in .bin) */
    .flash.appdesc : ALIGN(0x10)
    {
        _rodata_start = ABSOLUTE(.);
        KEEP(*(.rodata_desc .rodata_desc.*))
        KEEP(*(.flash.appdesc .flash.appdesc.*))
    } > flash_seg

    .flash.rodata : ALIGN(0x10)
    {
        *(.rodata .rodata.*)
        *(.srodata .srodata.*)
        *(.flash.rodata .flash.rodata.*)
        . = ALIGN(16);
        _rodata_end = ABSOLUTE(.);
    } > flash_seg

    /* Align IROM to next 64KB MMU page (+0x20) so ESP-IDF 2nd-stage bootloader sees rom_index == 2 */
    .flash.pad (NOLOAD) :
    {
        . = ALIGN(0x10000) + 0x20;
    } > flash_seg

    /* 2. Cold / standard code in Flash XIP (.flash.text) */
    .flash.text : ALIGN(4)
    {
        _flash_text_start = ABSOLUTE(.);
        *(.flash.text .flash.text.*)
        *(.text.cold .text.cold.*)
        *(.text .text.*)
        *(.literal .literal.*)
        . = ALIGN(4);
        _flash_text_end = ABSOLUTE(.);
    } > flash_seg

    /* 4. Zero-wait-state IRAM: interrupt vectors, _start, and Hot-IRAM functions */
    .iram1.text : ALIGN(256)
    {
        _iram_start = ABSOLUTE(.);
        KEEP(*(.iram1.vectors))
        . = ALIGN(16);
        KEEP(*(.iram1.entry))
        *(.iram1.text .iram1.text.*)
        *(.iram0.text .iram0.text.*)
        *(.text.hot .text.hot.*)
        . = ALIGN(4);
        _iram_end = ABSOLUTE(.);
    } > sram_seg

    /* 5. Initialized data in HP SRAM */
    .dram0.data : ALIGN(16)
    {
        _data_start = ABSOLUTE(.);
        *(.data .data.*)
        *(.sdata .sdata.*)
        *(.dram0.data .dram0.data.*)
        . = ALIGN(16);
        _data_end = ABSOLUTE(.);
    } > sram_seg

    /* Global pointer for GP-relative relaxation */
    __global_pointer$ = _data_start + 0x800;

    /* 6. Zero-initialized BSS in HP SRAM */
    .dram0.bss (NOLOAD) : ALIGN(16)
    {
        _bss_start = ABSOLUTE(.);
        *(.sbss .sbss.*)
        *(.bss .bss.*)
        *(COMMON)
        *(.dram0.bss .dram0.bss.*)
        . = ALIGN(16);
        _bss_end = ABSOLUTE(.);
    } > sram_seg

    /* 7. Separate persistent heap (8 KB) and scoped bump arena (8 KB), NOLOAD */
    .dram0.heap (NOLOAD) : ALIGN(16)
    {
        _blood_heap_start = ABSOLUTE(.);
        . += 8192;
        _blood_heap_end = ABSOLUTE(.);
    } > sram_seg

    .dram0.arena (NOLOAD) : ALIGN(16)
    {
        _blood_arena_start = ABSOLUTE(.);
        . += 8192;
        _blood_arena_end = ABSOLUTE(.);
    } > sram_seg

    /* Top of stack at end of usable HP SRAM (16-byte aligned) */
    _stack_top = ORIGIN(sram_seg) + LENGTH(sram_seg);
    ASSERT(_blood_arena_end + 65536 <= _stack_top, "SRAM overflow: leave at least 64KB for stack")

    /DISCARD/ :
    {
        *(.eh_frame .eh_frame.*)
        *(.note.GNU-stack)
        *(.comment)
    }
}
