/* ============================================================================
 * ESP32-C6 (RV32IMAC) Bare-Metal Startup & Trap Vector Table
 * ============================================================================ */

    .section .iram1.vectors, "ax", @progbits
    .balign 256
    .option push
    .option norvc
    .global _vector_table
_vector_table:
    /* Vectored mtvec entry 0: synchronous exceptions (guaranteed 4-byte slots via norvc) */
    j _trap_handler
    /* Entries 1..31: external/interrupt vectors (all route to _trap_handler for now) */
    .rept 31
    j _trap_handler
    .endr
    .option pop

    .section .iram1.entry, "ax", @progbits
    .global _start
    .type _start, @function
_start:
    /* Disable machine interrupts during boot */
    csrw mie, zero
    csrci mstatus, 8

    /* Initialize stack pointer and global pointer */
    .option push
    .option norelax
    la gp, __global_pointer$
    .option pop
    la sp, _stack_top

    /* Install vectored trap handler (mtvec = _vector_table | 1) */
    la t0, _vector_table
    ori t0, t0, 1
    csrw mtvec, t0

    /* Zero .dram0.bss */
    la t0, _bss_start
    la t1, _bss_end
1:
    bgeu t0, t1, 2f
    sw zero, 0(t0)
    addi t0, t0, 4
    j 1b
2:
    /* Run C early hardware init (WDT disable, 160 MHz PLL check, CSR_PCCR enable) */
    call esp_early_hw_init

    /* Call application entry (Blood / Rust / C++) */
    call esp_app_main

    /* Flush UART and halt cleanly */
    call esp_uart_flush
3:
    wfi
    j 3b
    .size _start, . - _start

    .section .iram1.text, "ax", @progbits
    .balign 4
    .global _trap_handler
    .type _trap_handler, @function
_trap_handler:
    /* Save mcause, mepc, mtval before resetting SP to a known-valid SRAM stack */
    csrr a0, mcause
    csrr a1, mepc
    csrr a2, mtval
    la sp, _stack_top
    call esp_on_cpu_trap
4:
    wfi
    j 4b
    .size _trap_handler, . - _trap_handler
