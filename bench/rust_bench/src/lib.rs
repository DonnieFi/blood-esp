//! ESP32-C6 3-Way Embedded Benchmark Suite — Safe Idiomatic `no_std` Rust
//!
//! All 5 compute workloads live inside `#[forbid(unsafe_code)] mod workloads`.
//! Only the bare-metal FFI harness and `mmio_gpio_burst_kernel` (volatile MMIO)
//! use `unsafe`.

#![cfg_attr(not(test), no_std)]

#[cfg(not(test))]
use core::hint::black_box;
#[cfg(not(test))]
use core::sync::atomic::{compiler_fence, Ordering};

#[cfg(not(test))]
extern "C" {
    fn esp_read_cycles() -> u32;
    fn esp_icache_invalidate();
    fn esp_cpu_freq_mhz() -> u32;
    fn esp_uart_puts(s: *const u8);
    fn esp_uart_putc(ch: u8);
    fn esp_uart_print_u32(val: u32);
    fn esp_uart_flush();
    fn esp_wfi();
    fn esp_bench_report(name: *const u8, cycles: u32, checksum: u32);
}

#[cfg(not(test))]
#[panic_handler]
fn panic(_info: &core::panic::PanicInfo) -> ! {
    unsafe {
        esp_uart_puts(b"[RUST PANIC]\n\0".as_ptr());
        esp_uart_flush();
        loop {
            esp_wfi();
        }
    }
}

/* ============================================================================
 * 100% Safe Compute Workloads (compile-time guaranteed zero `unsafe`)
 * ============================================================================ */
#[forbid(unsafe_code)]
pub mod workloads {
    pub fn init_buf_4k(buf: &mut [u8; 4096]) {
        let mut i = 0;
        while i < 4096 {
            buf[i] = ((i * 37 + 13) & 0xFF) as u8;
            i += 1;
        }
    }

    pub fn init_crc32_table(table: &mut [u32; 256]) {
        let mut i: u32 = 0;
        while i < 256 {
            let mut c = i;
            let mut b = 0;
            while b < 8 {
                c = if (c & 1) != 0 {
                    (c >> 1) ^ 0xEDB8_8320
                } else {
                    c >> 1
                };
                b += 1;
            }
            table[i as usize] = c;
            i += 1;
        }
    }

    #[inline(always)]
    fn put_u16_le(buf: &mut [u8], o: usize, v: u16) {
        buf[o] = (v & 0xFF) as u8;
        buf[o + 1] = ((v >> 8) & 0xFF) as u8;
    }

    #[inline(always)]
    fn put_u32_le(buf: &mut [u8], o: usize, v: u32) {
        buf[o] = (v & 0xFF) as u8;
        buf[o + 1] = ((v >> 8) & 0xFF) as u8;
        buf[o + 2] = ((v >> 16) & 0xFF) as u8;
        buf[o + 3] = ((v >> 24) & 0xFF) as u8;
    }

    pub fn init_telemetry_buf(buf: &mut [u8; 64 * 32]) {
        let mut f: u32 = 0;
        while f < 64 {
            let off = (f as usize) * 32;
            let magic: u16 = if f % 17 == 5 { 0xDEAD } else { 0xB10D };
            let seq: u16 = if f % 23 == 11 {
                (f as u16).wrapping_sub(2)
            } else {
                (f as u16).wrapping_add(100)
            };
            let temp_mc: i32 = if f % 29 == 19 {
                200_000
            } else {
                -20_000 + (f as i32) * 1850
            };
            let pressure_pa: u32 = if f % 31 == 25 {
                50_000
            } else {
                95_000 + f * 310
            };
            let humidity: u16 = if f == 47 {
                12_000
            } else {
                ((f * 137 + 2500) % 10_001) as u16
            };
            let flags: u16 = ((f * 3 + 1) & 0x0F) as u16;
            let ch0 = f.wrapping_mul(0x1021).wrapping_add(0x1111);
            let ch1 = f.wrapping_mul(0x2043).wrapping_add(0x2222);
            let ch2 = f.wrapping_mul(0x3065).wrapping_add(0x3333);
            let ch3 = f.wrapping_mul(0x4087).wrapping_add(0x4444);

            put_u16_le(buf, off, magic);
            put_u16_le(buf, off + 2, seq);
            put_u32_le(buf, off + 4, temp_mc as u32);
            put_u32_le(buf, off + 8, pressure_pa);
            put_u16_le(buf, off + 12, humidity);
            put_u16_le(buf, off + 14, flags);
            put_u32_le(buf, off + 16, ch0);
            put_u32_le(buf, off + 20, ch1);
            put_u32_le(buf, off + 24, ch2);
            put_u32_le(buf, off + 28, ch3);
            f += 1;
        }
    }

    pub fn init_fir_bufs(
        buf_a: &mut [i32; 528],
        buf_b: &mut [i32; 528],
        coeff: &mut [i32; 16],
    ) {
        const INIT_COEFF: [i32; 16] = [
            384, 640, 1024, 1536, 2176, 2816, 3584, 4224,
            4224, 3584, 2816, 2176, 1536, 1024, 640, 384,
        ];
        let mut k = 0;
        while k < 16 {
            coeff[k] = INIT_COEFF[k];
            k += 1;
        }
        let mut i: i32 = 0;
        while i < 528 {
            let a = ((i * 197 + 41) % 32_000) - 16_000;
            let b = ((i * 733 + 113) % 16_000) - 8_000;
            let s = (a + b) >> 1;
            buf_a[i as usize] = s;
            buf_b[i as usize] = s;
            i += 1;
        }
    }

    pub fn init_sm_packets(pkts: &mut [u32; 128 * 4]) {
        let mut x: u32 = 0xC6B1_00D5;
        let mut i = 0;
        while i < 128 * 4 {
            x ^= x << 13;
            x ^= x >> 17;
            x ^= x << 5;
            pkts[i] = x;
            i += 1;
        }
    }

    /* ------------------------------------------------------------------------
     * Workload 1: crc32_slice
     * ------------------------------------------------------------------------ */
    #[cfg(not(feature = "opt-safe"))]
    #[inline(always)]
    pub fn crc32_compute_body(data: &[u8], table: &[u32], init: u32) -> u32 {
        let mut crc = init;
        for &b in data {
            let idx = ((crc ^ (b as u32)) & 0xFF) as usize;
            crc = table[idx] ^ (crc >> 8);
        }
        crc ^ 0xFFFF_FFFF
    }

    #[cfg(feature = "opt-safe")]
    #[inline(always)]
    pub fn crc32_compute_body(data: &[u8], table: &[u32; 256], init: u32) -> u32 {
        let mut crc = init;
        for &b in data {
            let idx = ((crc ^ (b as u32)) & 0xFF) as usize;
            crc = table[idx] ^ (crc >> 8);
        }
        crc ^ 0xFFFF_FFFF
    }

    /* ------------------------------------------------------------------------
     * Workload 2: telemetry_parse
     * ------------------------------------------------------------------------ */
    #[cfg(not(feature = "opt-safe"))]
    #[inline(always)]
    fn rd_u16_le(b: &[u8], o: usize) -> u32 {
        (b[o] as u32) | ((b[o + 1] as u32) << 8)
    }

    #[cfg(not(feature = "opt-safe"))]
    #[inline(always)]
    fn rd_u32_le(b: &[u8], o: usize) -> u32 {
        (b[o] as u32)
            | ((b[o + 1] as u32) << 8)
            | ((b[o + 2] as u32) << 16)
            | ((b[o + 3] as u32) << 24)
    }

    #[cfg(not(feature = "opt-safe"))]
    #[inline(always)]
    fn parse_telemetry_frame(buf: &[u8], off: usize, min_seq: u32) -> Option<(u32, u32)> {
        let magic = rd_u16_le(buf, off);
        if magic != 0xB10D {
            return None;
        }
        let seq = rd_u16_le(buf, off + 2);
        if seq < min_seq {
            return None;
        }
        let temp_mc = rd_u32_le(buf, off + 4) as i32;
        let t_u = temp_mc.wrapping_add(40_000) as u32;
        if t_u > 165_000 {
            return None;
        }
        let pressure_pa = rd_u32_le(buf, off + 8);
        if pressure_pa.wrapping_sub(80_000) > 40_000 {
            return None;
        }
        let humidity = rd_u16_le(buf, off + 12);
        if humidity > 10_000 {
            return None;
        }

        let flags = rd_u16_le(buf, off + 14);
        let ch0 = rd_u32_le(buf, off + 16);
        let ch1 = rd_u32_le(buf, off + 20);
        let ch2 = rd_u32_le(buf, off + 24);
        let ch3 = rd_u32_le(buf, off + 28);

        let sensor_mix = ch0
            .wrapping_mul(3)
            .wrapping_add(ch1.wrapping_mul(5))
            .wrapping_add(ch2.wrapping_mul(7))
            .wrapping_add(ch3.wrapping_mul(11));
        let frame_val = t_u
            .wrapping_mul(17)
            .wrapping_add(pressure_pa)
            .wrapping_add(humidity.wrapping_mul(31))
            .wrapping_add(flags.wrapping_mul(257))
            .wrapping_add(seq.wrapping_mul(13))
            ^ sensor_mix;
        Some((seq, frame_val))
    }

    #[cfg(not(feature = "opt-safe"))]
    #[inline(always)]
    pub fn telemetry_parse_frames_body(buf: &[u8], n_frames: usize, seed: u32) -> u32 {
        let mut digest = seed;
        let mut min_seq: u32 = 0;
        let mut valid_count: u32 = 0;
        let len = buf.len();
        let mut off = 0usize;
        let mut rem = n_frames;

        while rem != 0 {
            if off + 32 > len {
                break;
            }
            if let Some((seq, frame_val)) = parse_telemetry_frame(buf, off, min_seq) {
                min_seq = seq + 1;
                valid_count = valid_count.wrapping_add(1);
                digest = digest
                    .rotate_left(5)
                    .wrapping_add(frame_val ^ 0x9E37_79B9);
            }
            off = off.wrapping_add(32);
            rem -= 1;
        }

        digest ^ valid_count.wrapping_mul(0x85EB_CA6B)
    }

    #[cfg(feature = "opt-safe")]
    #[cold]
    #[inline(always)]
    fn unlikely() {}

    #[cfg(feature = "opt-safe")]
    #[inline(always)]
    pub fn telemetry_parse_frames_body(buf: &[u8], n_frames: usize, seed: u32) -> u32 {
        let all = buf.as_chunks::<32>().0;
        let count = n_frames.min(all.len());
        let mut digest = seed;
        let mut min_seq: u32 = 0;
        let mut valid_count: u32 = 0;

        if let Some(frames) = all.get(..count) {
            let mut i = 0;
            while i < frames.len() {
                let c = &frames[i];
                let magic = u16::from_le_bytes([c[0], c[1]]) as u32;
                if magic == 0xB10D {
                    let seq = u16::from_le_bytes([c[2], c[3]]) as u32;
                    if seq >= min_seq {
                        let temp_mc = i32::from_le_bytes([c[4], c[5], c[6], c[7]]);
                        let t_u = (temp_mc as u32).wrapping_add(40_000);
                        if t_u <= 165_000 {
                            let pressure_pa = u32::from_le_bytes([c[8], c[9], c[10], c[11]]);
                            if pressure_pa.wrapping_sub(80_000) <= 40_000 {
                                let humidity = u16::from_le_bytes([c[12], c[13]]) as u32;
                                if humidity <= 10_000 {
                                    min_seq = seq + 1;
                                    valid_count = valid_count.wrapping_add(1);

                                    let flags = u16::from_le_bytes([c[14], c[15]]) as u32;
                                    let hdr_val = t_u
                                        .wrapping_mul(17)
                                        .wrapping_add(pressure_pa)
                                        .wrapping_add(humidity.wrapping_mul(31))
                                        .wrapping_add(flags.wrapping_mul(257))
                                        .wrapping_add(seq.wrapping_mul(13));

                                    let ch0 = u32::from_le_bytes([c[16], c[17], c[18], c[19]]);
                                    let ch1 = u32::from_le_bytes([c[20], c[21], c[22], c[23]]);
                                    let ch2 = u32::from_le_bytes([c[24], c[25], c[26], c[27]]);
                                    let ch3 = u32::from_le_bytes([c[28], c[29], c[30], c[31]]);
                                    let sensor_mix = ch0
                                        .wrapping_mul(3)
                                        .wrapping_add(ch1.wrapping_mul(5))
                                        .wrapping_add(ch2.wrapping_mul(7))
                                        .wrapping_add(ch3.wrapping_mul(11));

                                    let frame_val = hdr_val ^ sensor_mix;
                                    digest = digest
                                        .rotate_left(5)
                                        .wrapping_add(frame_val ^ 0x9E37_79B9);
                                } else {
                                    unlikely();
                                }
                            } else {
                                unlikely();
                            }
                        } else {
                            unlikely();
                        }
                    } else {
                        unlikely();
                    }
                } else {
                    unlikely();
                }
                i += 1;
            }
        }

        digest ^ valid_count.wrapping_mul(0x85EB_CA6B)
    }

    /* ------------------------------------------------------------------------
     * Workload 3: dsp_fir_q15
     * ------------------------------------------------------------------------ */
    #[cfg(not(feature = "opt-safe"))]
    #[inline(always)]
    pub fn dsp_fir_q15_kernel_body(out: &mut [i32], inp: &[i32], coeff: &[i32]) {
        let n = out.len();
        for i in 0..n {
            let mut acc: i32 = 0;
            for k in 0..16 {
                acc = acc.wrapping_add(inp[i + k].wrapping_mul(coeff[k]));
            }
            out[i] = acc >> 15;
        }
    }

    #[cfg(feature = "opt-safe")]
    #[inline(always)]
    pub fn dsp_fir_q15_kernel_body(out: &mut [i32], inp: &[i32], coeff: &[i32; 16]) {
        for (o, win) in out.iter_mut().zip(inp.array_windows::<16>()) {
            let mut acc: i32 = 0;
            for (&s, &c) in win.iter().zip(coeff.iter()) {
                acc = acc.wrapping_add(s.wrapping_mul(c));
            }
            *o = acc >> 15;
        }
    }

    pub fn hash_fir_output(out: &[i32]) -> u32 {
        let mut h: u32 = 0x811C_9DC5;
        for &v in out {
            h = (h ^ (v as u32)).wrapping_mul(0x0100_0193);
        }
        h
    }

    /* ------------------------------------------------------------------------
     * Workload 5: cold_flash_state_machine (4 distinct non-inlined stage kernels)
     * ------------------------------------------------------------------------ */
    #[inline(always)]
    pub fn sm_stage1_classify_body(state: u32, w0: u32, w1: u32, w2: u32, w3: u32) -> u32 {
        let op = (w0 >> 4) & 0xF;
        let s = state ^ w0;
        match op {
            0 => {
                let a = s.wrapping_add(w1.wrapping_mul(0x9E37_79B1));
                let mut b = (a ^ w2).rotate_left(7);
                if (b & 1) != 0 {
                    b = b.wrapping_add(w3 >> 3) ^ 0xA5A5_1234;
                } else {
                    b = b.wrapping_sub(w3 << 2) ^ 0x5A5A_4321;
                }
                b.wrapping_mul(0x85EB_CA6B) ^ (b >> 13)
            }
            1 => {
                let a = s.rotate_left(11) ^ w2.wrapping_add(0x1357_9BDF);
                let mut b = a.wrapping_mul(0xC2B2_AE35);
                if (w1 & 0x80) != 0 {
                    b = (b ^ w3.rotate_left(5)).wrapping_add(w1 & 0xFF);
                } else {
                    b = b.wrapping_add(w3.rotate_right(9)) ^ (w1 >> 8);
                }
                b ^ (b >> 16) ^ w0
            }
            2 => {
                let a = s.wrapping_sub(w1) ^ w2.wrapping_mul(0x27D4_EB2D);
                let mut b = a.rotate_left(13).wrapping_add(w3.rotate_left(19));
                if ((a ^ b) & 0x10) != 0 {
                    b = b.wrapping_mul(3).wrapping_add(0x7F4A_7C15);
                } else {
                    b = (b ^ 0x3C6E_F372).wrapping_add(a >> 5);
                }
                b ^ (s >> 7)
            }
            3 => {
                let a = (s ^ 0xDEAD_BEEF).wrapping_add(w1 >> 4);
                let b = (w2 ^ 0xCAFE_BABE).wrapping_mul(0x1B87_3593);
                let c = (a ^ b).rotate_left(9);
                if c < w3 {
                    return c.wrapping_add(w3.wrapping_mul(5)).wrapping_add(0x1122_3344);
                }
                c.wrapping_sub(w3) ^ w1.rotate_left(15)
            }
            4 => {
                let a = w0.wrapping_add(w1).wrapping_add(w2) ^ s.rotate_left(3);
                let mut b = a.wrapping_mul(0x0100_0193) ^ w3;
                let sub = w2 & 3;
                if sub == 0 {
                    b = b.wrapping_add(0x55AA_55AA).rotate_left(6);
                } else if sub == 1 {
                    b = (b ^ 0xAA55_AA55).rotate_right(11);
                } else {
                    b = b.wrapping_add(w0 >> 9).wrapping_sub(w1 >> 7);
                }
                b ^ (a >> 11)
            }
            5 => {
                let a = (s ^ w3).rotate_right(14);
                let b = a.wrapping_add(w1.wrapping_mul(0xCC9E_2D51)).rotate_left(15);
                let c = b.wrapping_mul(0x1B87_3593) ^ w2;
                if (c & 0x400) != 0 {
                    return c.wrapping_add(w0.rotate_left(21));
                }
                c ^ w0.rotate_right(7) ^ 0x9988_7766
            }
            6 => {
                let a = (s & 0xFFFF_0000) | (w1 & 0x0000_FFFF);
                let b = (w2 & 0xFFFF_0000) | (w3 & 0x0000_FFFF);
                let mut c = (a ^ b).wrapping_mul(0x045D_9F3B);
                c = (c ^ (c >> 16)).wrapping_mul(0x045D_9F3B);
                c ^ (c >> 16) ^ s
            }
            7 => {
                let a = s ^ w1.rotate_left(4) ^ w2.rotate_right(6);
                let mut b = a.wrapping_add(w3 & 0x0FFF_0FFF);
                if (s & 0x8000_0000) != 0 {
                    b = b.wrapping_mul(0x9E37_79B9) ^ (w0 << 3);
                } else {
                    b = (b ^ 0x6A09_E667).wrapping_add(w0 >> 3);
                }
                b.rotate_left(8).wrapping_sub(w1)
            }
            8 => {
                let a = w1 ^ (w2 << 7) ^ (w3 >> 5);
                let mut b = s.wrapping_add(a);
                b = (b ^ (b >> 15)).wrapping_mul(0x2C1B_3C6D);
                if (w3 & 4) != 0 {
                    b = b.wrapping_add(0xBB67_AE85);
                } else {
                    b ^= 0x3C6E_F372;
                }
                b ^ (b >> 12)
            }
            9 => {
                let a = s.wrapping_mul(0x0100_0193).wrapping_add(w2);
                let b = (a ^ w3).rotate_left(17);
                let c = b.wrapping_sub(w1.wrapping_mul(7));
                if (w0 & 0x200) != 0 {
                    return c ^ (c >> 9) ^ 0x510E_527F;
                }
                c.wrapping_add(c << 5).wrapping_add(0x9B05_688C)
            }
            10 => {
                let a = (s >> 1) ^ (w1 << 1);
                let b = (w2 >> 2) ^ (w3 << 2);
                let mut c = a.wrapping_add(b).rotate_left(12);
                if a > b {
                    c = (c ^ 0x1F83_D9AB).wrapping_add(w0 & 0xFFFF);
                } else {
                    c = c.wrapping_add(0x5BE0_CD19) ^ (w0 >> 16);
                }
                c.wrapping_mul(0x27D4_EB2F)
            }
            11 => {
                let a = s.wrapping_add(0x243F_6A88) ^ w1;
                let b = w2.wrapping_add(0x85A3_08D3) ^ w3;
                let c = a.rotate_left(5) ^ b.rotate_right(13);
                if (c & 7) == 3 {
                    return c.wrapping_add(w0.wrapping_mul(13)).wrapping_add(0x1319_8A2E);
                }
                c ^ w0.wrapping_mul(17) ^ 0x0370_7344
            }
            12 => {
                let a = (s ^ w2).wrapping_mul(0x94D0_49BB);
                let mut b = a.wrapping_add(w1).rotate_right(10);
                if ((w1 ^ w3) & 0x40) != 0 {
                    b = (b ^ (w3 << 4)).wrapping_add(0xA409_3822);
                } else {
                    b = b.wrapping_sub(w3 >> 4) ^ 0x299F_31D0;
                }
                b ^ (a >> 14)
            }
            13 => {
                let a = (s ^ 0x082E_FA98).rotate_left(23);
                let b = a.wrapping_add(w1 ^ w2).wrapping_add(w3);
                let mut c = b.wrapping_mul(0xD6E8_FEB9);
                if (b & 0x100) != 0 {
                    c ^= w2.rotate_left(11);
                } else {
                    c = c.wrapping_add(w1.rotate_right(11));
                }
                c ^ (c >> 16)
            }
            14 => {
                let a = s.wrapping_sub(w2 >> 3).wrapping_add(w3 << 3);
                let b = a ^ 0xEC4E_6C89;
                let c = b.rotate_left(19) ^ w1.wrapping_mul(0x045D_9F3B);
                if (w2 & 0x20) != 0 {
                    return c.wrapping_add(0x4528_21E6) ^ (w0 >> 2);
                }
                c.wrapping_sub(0x38D0_1377) ^ (w0 << 2)
            }
            _ => {
                let a = s ^ w1 ^ w2 ^ w3;
                let mut b = a.wrapping_mul(0x85EB_CA6B);
                b = (b ^ (b >> 13)).wrapping_mul(0xC2B2_AE35);
                if (w0 & 1) != 0 {
                    b = b.wrapping_add(s.rotate_left(7));
                } else {
                    b = b.wrapping_sub(s.rotate_right(7));
                }
                b ^ (b >> 16)
            }
        }
    }

    #[inline(always)]
    pub fn sm_stage2_cipher_body(t1: u32, w1: u32, w2: u32, w3: u32) -> u32 {
        let mut a = t1 ^ 0x6170_7865;
        let mut b = w1 ^ 0x3320_646E;
        let mut c = w2 ^ 0x7962_2D32;
        let mut d = w3 ^ 0x6B20_6574;
        let mode = t1 & 7;

        match mode {
            0 => {
                const RC: [u32; 4] = [0x9E37_79B9, 0x7F4A_7C15, 0xF39C_C060, 0x5CED_C834];
                let mut r = 0usize;
                loop {
                    let k = RC[r];
                    a = a.wrapping_add(b).wrapping_add(k);
                    d = (d ^ a).rotate_left(16);
                    c = c.wrapping_add(d);
                    b = (b ^ c).rotate_left(12);
                    a = a.wrapping_add(b);
                    d = (d ^ a).rotate_left(8);
                    c = c.wrapping_add(d);
                    b = (b ^ c).rotate_left(7);
                    r += 1;
                    if r == 4 {
                        break;
                    }
                }
            }
            1 => {
                const RC: [u32; 4] = [0x1082_276B, 0xF3A2_7251, 0xF86C_6A11, 0xD0C1_8E95];
                let mut r = 0usize;
                loop {
                    let k = RC[r];
                    a = a.rotate_right(8).wrapping_add(b) ^ k;
                    b = b.rotate_left(3) ^ a;
                    c = c.rotate_right(7).wrapping_add(d) ^ a;
                    d = d.rotate_left(2) ^ c;
                    a ^= d >> 5;
                    c = c.wrapping_add(b & 0xFFFF);
                    r += 1;
                    if r == 4 {
                        break;
                    }
                }
            }
            2 => {
                let mut s = 0u32;
                let mut r = 0usize;
                loop {
                    s = s.wrapping_add(0x9E37_79B9);
                    a = a.wrapping_add(((b << 4) ^ (b >> 5)).wrapping_add(b)) ^ s.wrapping_add(c);
                    b = b.wrapping_add(((a << 4) ^ (a >> 5)).wrapping_add(a)) ^ s.wrapping_add(d);
                    c ^= a.rotate_left(11);
                    d = d.wrapping_sub(b.rotate_right(9));
                    r += 1;
                    if r == 4 {
                        break;
                    }
                }
            }
            3 => {
                const RC: [u32; 4] = [0x9E37_7904, 0x9E37_7903, 0x9E37_7902, 0x9E37_7901];
                let mut r = 0usize;
                loop {
                    let rc = RC[r];
                    let x = a.rotate_left(24);
                    let y = b.rotate_left(9);
                    let z = c;
                    c = x ^ (z << 1) ^ ((y & z) << 2);
                    b = y ^ x ^ ((x | z) << 1);
                    a = z ^ y ^ ((x & y) << 3);
                    d = d.wrapping_add(a).wrapping_add(rc);
                    a ^= d.rotate_left(5);
                    r += 1;
                    if r == 4 {
                        break;
                    }
                }
            }
            4 => {
                const RC: [u32; 4] = [0xC3EF_E9DB, 0x4462_6B02, 0x79E2_7C8A, 0x78DF_30EC];
                let mut r = 0usize;
                loop {
                    let k = RC[r];
                    let n0 = (a ^ k).wrapping_add(b ^ d).rotate_left(9);
                    let n1 = (b ^ k).wrapping_add(c ^ a).rotate_right(5);
                    let n2 = (c ^ k).wrapping_add(d ^ b).rotate_right(3);
                    let n3 = a ^ n0 ^ n2;
                    a = n0;
                    b = n1;
                    c = n2;
                    d = n3;
                    r += 1;
                    if r == 4 {
                        break;
                    }
                }
            }
            5 => {
                const RC: [u32; 4] = [0x85EB_CA6B, 0xC2B2_AE35, 0x27D4_EB2D, 0x1656_67B1];
                let mut r = 0usize;
                loop {
                    let k = RC[r];
                    a = (a ^ (a >> 16)).wrapping_mul(k);
                    b = b.wrapping_add(a.rotate_left(13)) ^ c;
                    c = (c ^ (c >> 15)).wrapping_mul(0x045D_9F3B);
                    d = d.wrapping_sub(c.rotate_right(7)) ^ b;
                    r += 1;
                    if r == 4 {
                        break;
                    }
                }
            }
            6 => {
                const RC: [u32; 4] = [0xA5A5_5A5A, 0x3C3C_C3C3, 0x6969_9696, 0xF0F0_0F0F];
                let mut r = 0usize;
                loop {
                    let k = RC[r];
                    let f1 = (a.rotate_left(1) & a.rotate_left(8)) ^ a.rotate_left(2);
                    let na = b ^ f1 ^ k;
                    let f2 = (c.rotate_left(1) & c.rotate_left(8)) ^ c.rotate_left(2);
                    let nc = d ^ f2 ^ na;
                    b = a;
                    a = na;
                    d = c;
                    c = nc;
                    r += 1;
                    if r == 4 {
                        break;
                    }
                }
            }
            _ => {
                const RC: [u32; 4] = [0x6A09_E667, 0xBB67_AE85, 0x3C6E_F372, 0xA54F_F53A];
                let mut r = 0usize;
                loop {
                    let k = RC[r];
                    b ^= a.wrapping_add(d).wrapping_add(k).rotate_left(7);
                    c ^= b.wrapping_add(a).rotate_left(9);
                    d ^= c.wrapping_add(b).rotate_left(13);
                    a ^= d.wrapping_add(c).rotate_left(18);
                    r += 1;
                    if r == 4 {
                        break;
                    }
                }
            }
        }

        a.wrapping_add(b) ^ c.wrapping_sub(d) ^ (a ^ c).rotate_left(11)
    }

    #[inline(always)]
    pub fn sm_stage3_ecc_route_body(t2: u32, w0: u32, w2: u32, w3: u32) -> u32 {
        #[cfg(not(feature = "opt-safe"))]
        let p0 = (t2 ^ (t2 >> 16)) & 0xFFFF;
        #[cfg(not(feature = "opt-safe"))]
        let p1 = (p0 ^ (p0 >> 8)) & 0xFF;
        #[cfg(feature = "opt-safe")]
        let p0 = t2 ^ (t2 >> 16);
        #[cfg(feature = "opt-safe")]
        let p1 = p0 ^ (p0 >> 8);
        let syn = (p1 ^ (p1 >> 4)) & 0xF;
        let route = ((t2 >> 8) ^ syn) & 0xF;
        let x = t2 ^ syn.wrapping_mul(0x0101_0101);

        match route {
            0 => {
                let r = x.wrapping_add(w0.wrapping_mul(5));
                r.rotate_left(4) ^ w2 ^ 0x1111_2222
            }
            1 => {
                let r = x.wrapping_sub(w2.wrapping_mul(9));
                r.rotate_right(6).wrapping_add(w3 & 0x00FF_FFFF)
            }
            2 => {
                let mut r = (x ^ w3).wrapping_mul(0x1B87_3593);
                if (w0 & 8) != 0 {
                    r = r.wrapping_add(0x2222_3333);
                }
                r ^ (r >> 13) ^ w2
            }
            3 => {
                let r = x.rotate_left(9).wrapping_add(w0.rotate_right(5));
                r ^ w2.wrapping_mul(0x045D_9F3B) ^ w3
            }
            4 => {
                let mut r = x ^ (w2 >> 2) ^ (w3 << 5);
                if (x & 0x20) != 0 {
                    r = r.wrapping_mul(0x9E37_79B1);
                } else {
                    r = r.wrapping_add(0x4444_5555);
                }
                r ^ (w0 >> 11)
            }
            5 => {
                let r = (x & 0xFF00_FF00) | (w2 & 0x00FF_00FF);
                let s = (w0 & 0x00FF_00FF) | (w3 & 0xFF00_FF00);
                r.wrapping_add(s).rotate_left(13) ^ 0x5555_6666
            }
            6 => {
                let mut r = x.wrapping_add(w0).wrapping_add(w2).wrapping_add(w3);
                r = (r ^ (r >> 15)).wrapping_mul(0x85EB_CA6B);
                r ^ (r >> 11)
            }
            7 => {
                let r = (x ^ 0x7777_8888).rotate_right(17);
                if r > w2 {
                    return r.wrapping_sub(w2).wrapping_add(w3.rotate_left(3));
                }
                r.wrapping_add(w2).wrapping_sub(w0.rotate_right(3))
            }
            8 => {
                let r = x.wrapping_mul(7) ^ w0.wrapping_mul(11) ^ w2.wrapping_mul(13);
                r.wrapping_add(w3 >> 6).wrapping_add(0x8888_9999)
            }
            9 => {
                let mut r = x ^ w3.rotate_left(14);
                if (w2 & 0x100) != 0 {
                    r = r.wrapping_sub(w0) ^ 0x9999_AAAA;
                } else {
                    r = r.wrapping_add(w0) ^ 0xAAAA_9999;
                }
                r.rotate_left(7)
            }
            10 => {
                let r = (x >> 3)
                    .wrapping_add(w0 >> 5)
                    .wrapping_add(w2 >> 7)
                    .wrapping_add(w3 >> 9);
                r.wrapping_mul(0xC2B2_AE35) ^ x ^ 0xAAAA_BBBB
            }
            11 => {
                let r = (x.wrapping_sub(w0) ^ w2.wrapping_add(w3)).rotate_left(21);
                r ^ (r >> 10) ^ 0xBBBB_CCCC
            }
            12 => {
                let mut r = x ^ 0xCCCC_DDDD;
                if (w3 & 0x80) != 0 {
                    r = r.wrapping_add(w0.wrapping_mul(0x0100_0193));
                } else {
                    r = r.wrapping_sub(w2.wrapping_mul(0x0100_0193));
                }
                r.rotate_right(12) ^ w3
            }
            13 => {
                let r = (x ^ w0).rotate_left(6).wrapping_add((w2 ^ w3).rotate_left(18));
                r.wrapping_mul(0x27D4_EB2D) ^ (r >> 14)
            }
            14 => {
                let r = (x ^ (x << 7)).wrapping_add(w2 ^ (w3 >> 9));
                if (w0 & 2) != 0 {
                    return r ^ 0xEEEE_FFFF;
                }
                r.wrapping_add(0x0F0F_0F0F)
            }
            _ => {
                let mut r = x.wrapping_add((w0 ^ w2 ^ w3).rotate_right(8));
                r = (r ^ (r >> 16)).wrapping_mul(0x045D_9F3B);
                r ^ (r >> 16) ^ 0xFEDC_BA98
            }
        }
    }

    #[inline(always)]
    pub fn sm_stage4_compress_mac_body(t3: u32, state: u32, w0: u32, w1: u32) -> u32 {
        let mode = ((t3 >> 12) ^ (state >> 20)) & 0xF;
        let mut v0 = t3 ^ 0x736F_6D65;
        let mut v1 = state ^ 0x646F_7261;
        let mut v2 = w0 ^ 0x6C79_6765;
        let mut v3 = w1 ^ 0x7465_6462;

        let mut r = 0usize;
        loop {
            v0 = v0.wrapping_add(v1);
            v1 = v1.rotate_left(5) ^ v0;
            v0 = v0.rotate_left(16);
            v2 = v2.wrapping_add(v3);
            v3 = v3.rotate_left(8) ^ v2;
            v0 = v0.wrapping_add(v3);
            v3 = v3.rotate_left(13) ^ v0;
            v2 = v2.wrapping_add(v1);
            v1 = v1.rotate_left(7) ^ v2;
            v2 = v2.rotate_left(16);
            r += 1;
            if r == 2 {
                break;
            }
        }

        let mac = v0 ^ v1 ^ v2 ^ v3;
        match mode {
            0 => {
                let r = mac.wrapping_add(t3.wrapping_mul(3)).wrapping_add(0x1020_3040);
                if (r & 1) != 0 { r ^ w0.rotate_left(5) } else { r.wrapping_add(w1.rotate_right(7)) }
            }
            1 => {
                let r = mac.rotate_left(3) ^ state.wrapping_sub(w0);
                if (w1 & 2) != 0 { r.wrapping_mul(0x85EB_CA6B) } else { r.wrapping_add(w0 >> 4) }
            }
            2 => {
                let r = mac.wrapping_mul(0x9E37_79B9) ^ (w1 >> 4);
                if r < state { r.wrapping_sub(t3) } else { r ^ state ^ 0x2030_4050 }
            }
            3 => {
                let r = mac.wrapping_add(w0).rotate_right(9) ^ 0x3040_5060;
                if (t3 & 4) != 0 { r.wrapping_add(w1.wrapping_mul(7)) } else { r ^ w0.wrapping_mul(11) }
            }
            4 => {
                let r = (mac ^ (mac >> 11)).wrapping_add(w1.wrapping_mul(5));
                if (state & 8) != 0 { r.rotate_left(9) ^ state } else { r.rotate_right(11).wrapping_add(t3) }
            }
            5 => {
                let r = (mac ^ w1).rotate_left(13).wrapping_sub(t3);
                if (w0 & 16) != 0 { r ^ (r >> 15) ^ 0x5060_7080 } else { r.wrapping_add(w1 << 3) }
            }
            6 => {
                let r = mac.wrapping_add(state) ^ w0.rotate_left(7);
                if (mac & 32) != 0 { r.wrapping_mul(0xC2B2_AE35) ^ (r >> 13) } else { r.wrapping_sub(w1) }
            }
            7 => {
                let r = (mac ^ t3).wrapping_mul(0x85EB_CA6B) ^ (mac >> 15);
                if (w1 & 64) != 0 { r.wrapping_add(state.rotate_left(6)) } else { r ^ w0.rotate_right(8) }
            }
            8 => {
                let r = mac.rotate_right(5).wrapping_add(w0 & 0xFFFF).wrapping_sub(w1 >> 16);
                if (t3 & 128) != 0 { r ^ 0x8090_A0B0 } else { r.wrapping_add(t3.wrapping_mul(13)) }
            }
            9 => {
                let r = mac ^ state.rotate_left(19) ^ 0x90A0_B0C0;
                if (w0 & 256) != 0 { r.wrapping_add(w0).wrapping_mul(0x0100_0193) } else { r.wrapping_sub(w1 >> 5) }
            }
            10 => {
                let r = mac.wrapping_sub(w1).wrapping_mul(0x1B87_3593) ^ w0;
                if (state & 512) != 0 { r.rotate_left(15).wrapping_add(state) } else { r ^ (t3 << 2) }
            }
            11 => {
                let r = mac.wrapping_add(t3).rotate_left(11) ^ state;
                if r > w1 { r.wrapping_sub(w0.wrapping_mul(9)) } else { r.wrapping_add(w1.wrapping_mul(3)).wrapping_add(0xB0C0_D0E0) }
            }
            12 => {
                let r = (mac ^ (w0 << 3)).wrapping_add(w1 >> 3).wrapping_add(0xC0D0_E0F0);
                if (w1 & 1024) != 0 { (r ^ (r >> 16)).wrapping_mul(0x045D_9F3B) } else { r ^ t3 }
            }
            13 => {
                let r = (mac ^ state).rotate_right(14).wrapping_add(t3.wrapping_mul(7));
                if (mac & 2048) != 0 { r.wrapping_add((w0 ^ w1).rotate_left(10)) } else { r.wrapping_sub(state) }
            }
            14 => {
                let r = mac.wrapping_add(w0).wrapping_add(w1).wrapping_mul(0x0100_0193) ^ (t3 >> 6);
                if (t3 & 4096) != 0 { r ^ t3.rotate_right(13) ^ 0xE0F0_1020 } else { r.wrapping_add(w0) }
            }
            _ => {
                let r = mac.rotate_left(17) ^ t3.rotate_right(11) ^ state;
                if (w0 & 8192) != 0 { r.wrapping_mul(0x27D4_EB2D) ^ (r >> 12) } else { r.wrapping_add(w1 ^ t3) }
            }
        }
    }

    #[cfg(not(feature = "opt-safe"))]
    #[inline(always)]
    pub fn run_sm_pass_body(pkts: &[u32], state: u32) -> u32 {
        let mut s = state;
        let mut p = 0usize;
        loop {
            let base = p * 4;
            let w0 = pkts[base];
            let w1 = pkts[base + 1];
            let w2 = pkts[base + 2];
            let w3 = pkts[base + 3];
            let t1 = super::kernels::sm_stage1_classify(s, w0, w1, w2, w3);
            let t2 = super::kernels::sm_stage2_cipher(t1, w1, w2, w3);
            let t3 = super::kernels::sm_stage3_ecc_route(t2, w0, w2, w3);
            s = super::kernels::sm_stage4_compress_mac(t3, s, w0, w1);
            p += 1;
            if p == 128 {
                break;
            }
        }
        s
    }

    #[cfg(feature = "opt-safe")]
    #[inline(always)]
    pub fn run_sm_pass_body(pkts: &[u32], state: u32) -> u32 {
        let mut s = state;
        let all = pkts.as_chunks::<4>().0;
        let count = all.len().min(128);
        if let Some(chunks) = all.get(..count) {
            for &[w0, w1, w2, w3] in chunks {
                let t1 = super::kernels::sm_stage1_classify(s, w0, w1, w2, w3);
                let t2 = super::kernels::sm_stage2_cipher(t1, w1, w2, w3);
                let t3 = super::kernels::sm_stage3_ecc_route(t2, w0, w2, w3);
                s = super::kernels::sm_stage4_compress_mac(t3, s, w0, w1);
            }
        }
        s
    }

    /* ------------------------------------------------------------------------
     * Workload 6: fnv1a_4k
     * ------------------------------------------------------------------------ */
    #[inline(always)]
    pub fn fnv1a_compute_body(data: &[u8], init: u32) -> u32 {
        data.iter()
            .fold(init, |h, &b| (h ^ (b as u32)).wrapping_mul(0x0100_0193))
    }
}

/* ============================================================================
 * Non-Inlined Kernel Entry Points (optional .iram1.text placement)
 * Every compute body remains inside `#[forbid(unsafe_code)] pub mod workloads`.
 * ============================================================================ */
pub mod kernels {
    use super::workloads;

    #[cfg(not(feature = "opt-safe"))]
    #[cfg_attr(feature = "iram-hot", link_section = ".iram1.text")]
    #[inline(never)]
    pub fn crc32_compute(data: &[u8], table: &[u32], init: u32) -> u32 {
        workloads::crc32_compute_body(data, table, init)
    }

    #[cfg(feature = "opt-safe")]
    #[cfg_attr(feature = "iram-hot", link_section = ".iram1.text")]
    #[inline(never)]
    pub fn crc32_compute(data: &[u8], table: &[u32; 256], init: u32) -> u32 {
        workloads::crc32_compute_body(data, table, init)
    }

    #[cfg_attr(feature = "iram-hot", link_section = ".iram1.text")]
    #[inline(never)]
    pub fn telemetry_parse_frames(buf: &[u8], n_frames: usize, seed: u32) -> u32 {
        workloads::telemetry_parse_frames_body(buf, n_frames, seed)
    }

    #[cfg(not(feature = "opt-safe"))]
    #[cfg_attr(feature = "iram-hot", link_section = ".iram1.text")]
    #[inline(never)]
    pub fn dsp_fir_q15_kernel(out: &mut [i32], inp: &[i32], coeff: &[i32]) {
        workloads::dsp_fir_q15_kernel_body(out, inp, coeff)
    }

    #[cfg(feature = "opt-safe")]
    #[cfg_attr(feature = "iram-hot", link_section = ".iram1.text")]
    #[inline(never)]
    pub fn dsp_fir_q15_kernel(out: &mut [i32], inp: &[i32], coeff: &[i32; 16]) {
        workloads::dsp_fir_q15_kernel_body(out, inp, coeff)
    }

    #[cfg_attr(feature = "iram-hot", link_section = ".iram1.text")]
    #[inline(never)]
    pub fn sm_stage1_classify(state: u32, w0: u32, w1: u32, w2: u32, w3: u32) -> u32 {
        workloads::sm_stage1_classify_body(state, w0, w1, w2, w3)
    }

    #[cfg_attr(feature = "iram-hot", link_section = ".iram1.text")]
    #[inline(never)]
    pub fn sm_stage2_cipher(t1: u32, w1: u32, w2: u32, w3: u32) -> u32 {
        workloads::sm_stage2_cipher_body(t1, w1, w2, w3)
    }

    #[cfg_attr(feature = "iram-hot", link_section = ".iram1.text")]
    #[inline(never)]
    pub fn sm_stage3_ecc_route(t2: u32, w0: u32, w2: u32, w3: u32) -> u32 {
        workloads::sm_stage3_ecc_route_body(t2, w0, w2, w3)
    }

    #[cfg_attr(feature = "iram-hot", link_section = ".iram1.text")]
    #[inline(never)]
    pub fn sm_stage4_compress_mac(t3: u32, state: u32, w0: u32, w1: u32) -> u32 {
        workloads::sm_stage4_compress_mac_body(t3, state, w0, w1)
    }

    #[cfg_attr(feature = "iram-hot", link_section = ".iram1.text")]
    #[inline(never)]
    pub fn run_sm_pass(pkts: &[u32], state: u32) -> u32 {
        workloads::run_sm_pass_body(pkts, state)
    }

    #[cfg_attr(feature = "iram-hot", link_section = ".iram1.text")]
    #[inline(never)]
    pub fn fnv1a_compute(data: &[u8], init: u32) -> u32 {
        workloads::fnv1a_compute_body(data, init)
    }
}

/* ============================================================================
 * Workload 4: mmio_gpio_burst (direct `core::ptr::write_volatile`)
 * ============================================================================ */
#[cfg(not(test))]
#[cfg_attr(feature = "iram-hot", link_section = ".iram1.text")]
#[inline(never)]
fn mmio_gpio_burst_kernel(pairs: u32) -> u32 {
    const W1TS: *mut u32 = 0x6009_1008 as *mut u32;
    const W1TC: *mut u32 = 0x6009_100C as *mut u32;
    const MASK: u32 = 1u32 << 2;
    let mut rem = pairs;
    while rem != 0 {
        rem -= 1;
        unsafe {
            core::ptr::write_volatile(W1TS, MASK);
            core::ptr::write_volatile(W1TC, MASK);
        }
    }
    pairs.wrapping_mul(2) ^ 0x6009_1008
}

/* ============================================================================
 * Bare-Metal ESP32-C6 Entry Point & Static SRAM Buffers (.dram0.bss)
 * ============================================================================ */
#[cfg(not(test))]
static mut G_BUF_4K: [u8; 4096] = [0; 4096];
#[cfg(not(test))]
static mut G_CRC_TABLE: [u32; 256] = [0; 256];
#[cfg(not(test))]
static mut G_TELEM_BUF: [u8; 64 * 32] = [0; 64 * 32];
#[cfg(not(test))]
static mut G_FIR_A: [i32; 528] = [0; 528];
#[cfg(not(test))]
static mut G_FIR_B: [i32; 528] = [0; 528];
#[cfg(not(test))]
static mut G_FIR_COEFF: [i32; 16] = [0; 16];
#[cfg(not(test))]
static mut G_SM_PKTS: [u32; 128 * 4] = [0; 128 * 4];

#[cfg(not(test))]
#[no_mangle]
pub extern "C" fn esp_app_main() -> i32 {
    unsafe {
        #[cfg(feature = "opt-oz")]
        esp_uart_puts(b"=== BENCH_START lang=rust opt=Oz ===\n\0".as_ptr());
        #[cfg(all(feature = "opt-safe", feature = "iram-hot", not(feature = "opt-oz")))]
        esp_uart_puts(b"=== BENCH_START lang=rust opt=O3_opt_iram ===\n\0".as_ptr());
        #[cfg(all(feature = "opt-safe", not(feature = "iram-hot"), not(feature = "opt-oz")))]
        esp_uart_puts(b"=== BENCH_START lang=rust opt=O3_opt ===\n\0".as_ptr());
        #[cfg(all(not(feature = "opt-safe"), not(feature = "opt-oz")))]
        esp_uart_puts(b"=== BENCH_START lang=rust opt=O3 ===\n\0".as_ptr());

        esp_uart_puts(b"CPU_MHZ=\0".as_ptr());
        esp_uart_print_u32(esp_cpu_freq_mhz());
        esp_uart_putc(b'\n');
        esp_uart_flush();

        let buf_4k = &mut *core::ptr::addr_of_mut!(G_BUF_4K);
        let crc_table = &mut *core::ptr::addr_of_mut!(G_CRC_TABLE);
        let telem_buf = &mut *core::ptr::addr_of_mut!(G_TELEM_BUF);
        let fir_a = &mut *core::ptr::addr_of_mut!(G_FIR_A);
        let fir_b = &mut *core::ptr::addr_of_mut!(G_FIR_B);
        let fir_coeff = &mut *core::ptr::addr_of_mut!(G_FIR_COEFF);
        let sm_pkts = &mut *core::ptr::addr_of_mut!(G_SM_PKTS);

        // 1. crc32_slice
        workloads::init_buf_4k(buf_4k);
        workloads::init_crc32_table(crc_table);
        let data_slice: &[u8] = black_box(&buf_4k[..]);
        #[cfg(not(feature = "opt-safe"))]
        let table_arg: &[u32] = black_box(&crc_table[..]);
        #[cfg(feature = "opt-safe")]
        let table_arg: &[u32; 256] = black_box(&*crc_table);
        let mut state = black_box(0xFFFF_FFFFu32);
        let mut checksum = 0u32;
        compiler_fence(Ordering::SeqCst);
        let t0 = esp_read_cycles();
        compiler_fence(Ordering::SeqCst);
        for _ in 0..10 {
            let c = kernels::crc32_compute(data_slice, table_arg, state);
            checksum ^= c;
            state = c ^ 0xFFFF_FFFF;
        }
        compiler_fence(Ordering::SeqCst);
        let t1 = esp_read_cycles();
        compiler_fence(Ordering::SeqCst);
        esp_bench_report(
            b"crc32_slice\0".as_ptr(),
            t1.wrapping_sub(t0),
            black_box(checksum),
        );

        // 2. telemetry_parse
        workloads::init_telemetry_buf(telem_buf);
        let tslice: &[u8] = black_box(&telem_buf[..]);
        let n_frames: usize = black_box(64usize);
        let mut acc = black_box(0x1234_5678u32);
        compiler_fence(Ordering::SeqCst);
        let t0 = esp_read_cycles();
        compiler_fence(Ordering::SeqCst);
        for iter in 0..20u32 {
            acc = kernels::telemetry_parse_frames(tslice, n_frames, acc ^ iter);
        }
        compiler_fence(Ordering::SeqCst);
        let t1 = esp_read_cycles();
        compiler_fence(Ordering::SeqCst);
        esp_bench_report(
            b"telemetry_parse\0".as_ptr(),
            t1.wrapping_sub(t0),
            black_box(acc),
        );

        // 3. dsp_fir_q15
        workloads::init_fir_bufs(fir_a, fir_b, fir_coeff);
        #[cfg(not(feature = "opt-safe"))]
        let coeff: &[i32] = black_box(&fir_coeff[..]);
        #[cfg(feature = "opt-safe")]
        let coeff: &[i32; 16] = black_box(&*fir_coeff);
        let n_out: usize = black_box(512usize);
        let fir_a_s: &mut [i32] = black_box(&mut fir_a[..]);
        let fir_b_s: &mut [i32] = black_box(&mut fir_b[..]);
        compiler_fence(Ordering::SeqCst);
        let t0 = esp_read_cycles();
        compiler_fence(Ordering::SeqCst);
        for iter in 0..10 {
            if (iter & 1) == 0 {
                kernels::dsp_fir_q15_kernel(&mut fir_b_s[..n_out], fir_a_s, coeff);
            } else {
                kernels::dsp_fir_q15_kernel(&mut fir_a_s[..n_out], fir_b_s, coeff);
            }
        }
        compiler_fence(Ordering::SeqCst);
        let t1 = esp_read_cycles();
        compiler_fence(Ordering::SeqCst);
        let fir_hash = workloads::hash_fir_output(&fir_a_s[..512]);
        esp_bench_report(
            b"dsp_fir_q15\0".as_ptr(),
            t1.wrapping_sub(t0),
            black_box(fir_hash),
        );

        // 4. mmio_gpio_burst
        let pairs = black_box(5000u32);
        compiler_fence(Ordering::SeqCst);
        let t0 = esp_read_cycles();
        compiler_fence(Ordering::SeqCst);
        let mmio_chk = mmio_gpio_burst_kernel(pairs);
        compiler_fence(Ordering::SeqCst);
        let t1 = esp_read_cycles();
        compiler_fence(Ordering::SeqCst);
        esp_bench_report(
            b"mmio_gpio_burst\0".as_ptr(),
            t1.wrapping_sub(t0),
            black_box(mmio_chk),
        );

        // 5. cold_flash_state_machine (cold + warm)
        workloads::init_sm_packets(sm_pkts);
        let pkts_slice: &[u32] = black_box(&sm_pkts[..]);
        let seed_cold = black_box(0x2026_C601u32);
        esp_icache_invalidate();
        compiler_fence(Ordering::SeqCst);
        let tc0 = esp_read_cycles();
        compiler_fence(Ordering::SeqCst);
        let cold_res = kernels::run_sm_pass(pkts_slice, seed_cold);
        compiler_fence(Ordering::SeqCst);
        let tc1 = esp_read_cycles();
        compiler_fence(Ordering::SeqCst);

        let mut warm_res = black_box(0x2026_C601u32);
        compiler_fence(Ordering::SeqCst);
        let tw0 = esp_read_cycles();
        compiler_fence(Ordering::SeqCst);
        for _ in 0..10 {
            warm_res = kernels::run_sm_pass(pkts_slice, warm_res);
        }
        compiler_fence(Ordering::SeqCst);
        let tw1 = esp_read_cycles();
        compiler_fence(Ordering::SeqCst);

        esp_bench_report(
            b"cold_flash_state_machine_cold\0".as_ptr(),
            tc1.wrapping_sub(tc0),
            black_box(cold_res),
        );
        esp_bench_report(
            b"cold_flash_state_machine_warm\0".as_ptr(),
            tw1.wrapping_sub(tw0),
            black_box(warm_res),
        );

        // 6. fnv1a_4k
        workloads::init_buf_4k(buf_4k);
        let fdata: &[u8] = black_box(&buf_4k[..]);
        let mut h = black_box(0x811C_9DC5u32);
        compiler_fence(Ordering::SeqCst);
        let t0 = esp_read_cycles();
        compiler_fence(Ordering::SeqCst);
        for iter in 0..20u32 {
            h = kernels::fnv1a_compute(fdata, h ^ iter);
        }
        compiler_fence(Ordering::SeqCst);
        let t1 = esp_read_cycles();
        compiler_fence(Ordering::SeqCst);
        esp_bench_report(
            b"fnv1a_4k\0".as_ptr(),
            t1.wrapping_sub(t0),
            black_box(h),
        );

        esp_uart_puts(b"=== BENCH_DONE ===\n\0".as_ptr());
        esp_uart_flush();
    }
    0
}

#[cfg(test)]
mod tests {
    use super::{kernels, workloads};

    #[test]
    fn verify_all_reference_checksums() {
        // 1. crc32_slice
        let mut buf_4k = [0u8; 4096];
        let mut table = [0u32; 256];
        workloads::init_buf_4k(&mut buf_4k);
        workloads::init_crc32_table(&mut table);
        let mut state = 0xFFFF_FFFFu32;
        let mut c1 = 0u32;
        for _ in 0..10 {
            let c = kernels::crc32_compute(&buf_4k, &table, state);
            c1 ^= c;
            state = c ^ 0xFFFF_FFFF;
        }
        assert_eq!(c1, 0x2f24_5a0a, "crc32_slice mismatch");

        // 2. telemetry_parse
        let mut telem = [0u8; 64 * 32];
        workloads::init_telemetry_buf(&mut telem);
        let mut c2 = 0x1234_5678u32;
        for iter in 0..20u32 {
            c2 = kernels::telemetry_parse_frames(&telem, 64, c2 ^ iter);
        }
        assert_eq!(c2, 0x5655_da5d, "telemetry_parse mismatch");

        // 3. dsp_fir_q15
        let mut fir_a = [0i32; 528];
        let mut fir_b = [0i32; 528];
        let mut fir_coeff = [0i32; 16];
        workloads::init_fir_bufs(&mut fir_a, &mut fir_b, &mut fir_coeff);
        for iter in 0..10 {
            if (iter & 1) == 0 {
                kernels::dsp_fir_q15_kernel(&mut fir_b[..512], &fir_a, &fir_coeff);
            } else {
                kernels::dsp_fir_q15_kernel(&mut fir_a[..512], &fir_b, &fir_coeff);
            }
        }
        let c3 = workloads::hash_fir_output(&fir_a[..512]);
        assert_eq!(c3, 0x833d_4c83, "dsp_fir_q15 mismatch");

        // 4. mmio_gpio_burst checksum
        let c4 = (5000u32 * 2) ^ 0x6009_1008;
        assert_eq!(c4, 0x6009_3718, "mmio_gpio_burst mismatch");

        // 5. cold_flash_state_machine
        let mut pkts = [0u32; 128 * 4];
        workloads::init_sm_packets(&mut pkts);
        let c5_cold = kernels::run_sm_pass(&pkts, 0x2026_C601);
        assert_eq!(c5_cold, 0x44fd_f96a, "cold_flash_state_machine_cold mismatch");
        let mut c5_warm = 0x2026_C601u32;
        for _ in 0..10 {
            c5_warm = kernels::run_sm_pass(&pkts, c5_warm);
        }
        assert_eq!(c5_warm, 0x3f3c_345e, "cold_flash_state_machine_warm mismatch");

        // 6. fnv1a_4k
        let mut c6 = 0x811C_9DC5u32;
        for iter in 0..20u32 {
            c6 = kernels::fnv1a_compute(&buf_4k, c6 ^ iter);
        }
        assert_eq!(c6, 0x0bd3_5dc5, "fnv1a_4k mismatch");
    }
}
