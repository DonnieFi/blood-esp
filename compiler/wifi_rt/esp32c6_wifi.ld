/* ============================================================================
 * ESP32-C6 (RV32IMAC) Linker Script for blood-esp Bare-Metal Wi-Fi Runtime
 *
 * Memory Map (ESP32-C6 QFN40, 512 KB HP SRAM, 4..16 MB QSPI Flash XIP):
 *   - 0x42000020 .. 0x423FFFFF : Flash XIP (DROM .flash.appdesc/.rodata + IROM .flash.text)
 *   - 0x40800000 .. 0x4086E000 : Loadable HP SRAM (.iram1.text + .dram0.data)
 *                                (kept below 0x4086E610 so ESP-IDF 2nd-stage bootloader never overlaps)
 *   - _data_end  .. 0x4087C000 : NOLOAD HP SRAM (.dram0.bss + Blood arena + Wi-Fi Heap + Main Stack)
 *                                (safely below ROM static BSS at 0x4087FCE8..0x4087FFFF!)
 *
 * Main Stack Sizing:
 *   Defaults to 64 KB (`DEFINED(_wifi_main_stack_size) ? _wifi_main_stack_size : 65536`),
 *   leaving ~240+ KB for the Wi-Fi blob heap. Large stack-allocated firmware
 *   can override via `--defsym=_wifi_main_stack_size=151552` (works regardless
 *   of argument order relative to `-T`) or `blood-esp build --wifi --wifi-stack-kb 148`.
 * ============================================================================ */

ENTRY(_start)

MEMORY
{
    flash_seg (RX)  : ORIGIN = 0x42000020, LENGTH = 0x00400000 - 0x20
    sram_seg  (RWX) : ORIGIN = 0x40800000, LENGTH = 0x0007C000
}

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
        *(.rodata_wlog* .rodata_wlog.*)
        *(.rodata1)
        . = ALIGN(16);
        _rodata_end = ABSOLUTE(.);
    } > flash_seg

    /* Align IROM to next 64KB MMU page (+0x20) so 2nd-stage bootloader sees rom_index == 2 */
    .flash.pad (NOLOAD) :
    {
        . = ALIGN(0x10000) + 0x20;
    } > flash_seg

    /* 2. Flash XIP code: cold Blood code + non-IRAM Wi-Fi blob code */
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

    /* 3. Zero-wait-state IRAM: vectors, _start, RTOS ISR/switch, Hot-IRAM Blood, Wi-Fi blob IRAM */
    .iram1.text : ALIGN(256)
    {
        _iram_start = ABSOLUTE(.);
        KEEP(*(.iram1.vectors))
        . = ALIGN(16);
        KEEP(*(.iram1.entry))
        *(.iram1 .iram1.*)
        *(.iram0.text .iram0.text.*)
        *(.wifi0iram .wifi0iram.*)
        *(.wifirxiram .wifirxiram.*)
        *(.wifiextrairam .wifiextrairam.*)
        *(.wifislpiram .wifislpiram.*)
        *(.wifislprxiram .wifislprxiram.*)
        *(.phyiram .phyiram.*)
        *(.coexiram .coexiram.*)
        *(.text.hot .text.hot.*)
        . = ALIGN(4);
        _iram_end = ABSOLUTE(.);
    } > sram_seg

    /* 4. Initialized data in HP SRAM */
    .dram0.data : ALIGN(16)
    {
        _data_start = ABSOLUTE(.);
        *(.data .data.*)
        *(.sdata .sdata.*)
        *(.dram0.data .dram0.data.*)
        *(.dram1 .dram1.*)
        *(.wifislpdata .wifislpdata.*)
        . = ALIGN(16);
        _data_end = ABSOLUTE(.);
    } > sram_seg

    __global_pointer$ = _data_start + 0x800;

    /* 5. Zero-initialized BSS in HP SRAM (NOLOAD: may extend past 0x4086E000 up to 0x4087C000) */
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

    /* 6. Tiny Blood embedded arena (4 KB; Blood code itself allocates 0 bytes!) */
    .dram0.arena (NOLOAD) : ALIGN(16)
    {
        _blood_arena_start = ABSOLUTE(.);
        . += 4096;
        _blood_arena_end = ABSOLUTE(.);
    } > sram_seg

    /* 7. Wi-Fi Blob + RTOS Task Stack Heap (remaining HP SRAM minus _wifi_main_stack_size)
     * Uses DEFINED() instead of PROVIDE() so --defsym=_wifi_main_stack_size=... works in LLD
     * regardless of whether --defsym is passed before or after -T esp32c6_wifi.ld! */
    _wifi_heap_start = ALIGN(_blood_arena_end, 16);
    _stack_top = ORIGIN(sram_seg) + LENGTH(sram_seg);
    _wifi_resolved_stack_size = DEFINED(_wifi_main_stack_size) ? _wifi_main_stack_size : 65536;
    _wifi_heap_end = (_stack_top - _wifi_resolved_stack_size) & ~15;

    ASSERT(_data_end <= 0x4086E000, "Loadable SRAM overflow past 0x4086E000")
    ASSERT(_wifi_resolved_stack_size >= 16384, "Main stack size (_wifi_main_stack_size) must be >= 16 KB")
    ASSERT(_wifi_heap_start + 65536 <= _wifi_heap_end, "Not enough HP SRAM left for Wi-Fi blob heap (need >= 64 KB)")

    /DISCARD/ :
    {
        *(.eh_frame .eh_frame.*)
        *(.note.GNU-stack)
        *(.comment)
        *(.riscv.attributes)
    }
}
