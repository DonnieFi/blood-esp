/* ============================================================================
 * ESP32-C6 Hardware Init, PHY Calibration, SoftAP Bringup & Raw Ethernet Ring
 * (Verified against esp-hal/esp-phy, esp-hal/esp-radio & esp-idf v5.4 headers)
 * ============================================================================ */

#include "wifi_rt.h"

extern int  ets_printf(const char *fmt, ...);
extern void ets_delay_us(uint32_t us);
extern void ets_update_cpu_frequency(uint32_t ticks_per_us);
extern int  ets_efuse_get_mac(uint8_t *mac);
extern void disable_default_watchdog(void);
extern void *memcpy(void *dst, const void *src, size_t n);
extern void *memset(void *dst, int c, size_t n);

extern void wifi_rt_install_rom_syscalls(void);

/* ============================================================================
 * Verified ESP32-C6 Register Addresses & Bit Masks
 * ============================================================================ */

#define REG32(addr) (*(volatile uint32_t *)(uintptr_t)(addr))

#define TIMG0_WDTCONFIG0_REG          0x60008048u
#define TIMG0_WDTFEED_REG             0x60008060u
#define TIMG0_WDTWPROTECT_REG         0x60008064u
#define TIMG1_WDTCONFIG0_REG          0x60009048u
#define TIMG1_WDTFEED_REG             0x60009060u
#define TIMG1_WDTWPROTECT_REG         0x60009064u
#define LP_WDT_CONFIG0_REG            0x600B1C00u
#define LP_WDT_FEED_REG               0x600B1C14u
#define LP_WDT_WPROTECT_REG           0x600B1C18u
#define LP_WDT_SWD_CONFIG_REG         0x600B1C1Cu
#define LP_WDT_SWD_WPROTECT_REG       0x600B1C20u
#define WDT_WKEY_VALUE                0x50D83AA1u
#define TIMG_WDT_CONF_UPDATE_EN       (1u << 22)

#define SYSTIMER_CONF_REG             0x6000A000u

#define PCR_SYSCLK_CONF_REG           0x60096110u
#define PCR_CPU_FREQ_CONF_REG         0x60096118u
#define PCR_AHB_FREQ_CONF_REG         0x6009611Cu
#define PCR_APB_FREQ_CONF_REG         0x60096120u

#define HP_APM_FUNC_CTRL_REG          0x600990C4u
#define LP_APM0_FUNC_CTRL_REG         0x600998C4u
#define LP_APM_FUNC_CTRL_REG          0x600B38C4u

#define MODEM_SYSCON_CLK_CONF_REG     0x600A9804u
#define MODEM_SYSCON_CLK_POWER_ST_REG 0x600A980Cu
#define MODEM_SYSCON_MODEM_RST_REG    0x600A9810u
#define MODEM_SYSCON_CLK_CONF1_REG    0x600A9814u

#define MODEM_LPCON_WIFI_LP_CLK_REG   0x600AF00Cu
#define MODEM_LPCON_I2C_MST_CLK_REG   0x600AF010u
#define MODEM_LPCON_CLK_CONF_REG      0x600AF018u
#define MODEM_LPCON_CLK_POWER_ST_REG  0x600AF020u

#define PMU_HP_ACTIVE_DIG_POWER_REG   0x600B0000u
#define PMU_HP_ACTIVE_ICG_FUNC_REG    0x600B0004u
#define PMU_HP_ACTIVE_ICG_APB_REG     0x600B0008u
#define PMU_HP_ACTIVE_ICG_MODEM_REG   0x600B000Cu
#define PMU_HP_ACTIVE_HP_CK_POWER_REG 0x600B0014u
#define PMU_HP_ACTIVE_BIAS_REG        0x600B0018u
#define PMU_HP_ACTIVE_HP_REG0_REG     0x600B0028u
#define PMU_HP_ACTIVE_XTAL_REG        0x600B0030u
#define PMU_IMM_HP_CK_POWER_REG       0x600B00CCu
#define PMU_IMM_SLEEP_SYSCLK_REG      0x600B00D0u
#define PMU_IMM_MODEM_ICG_REG         0x600B00DCu
#define PMU_POWER_PD_TOP_CNTL_REG     0x600B00F4u
#define PMU_POWER_PD_HPAON_CNTL_REG   0x600B00F8u
#define PMU_POWER_PD_HPCPU_CNTL_REG   0x600B00FCu
#define PMU_POWER_PD_HPWIFI_CNTL_REG  0x600B0104u
#define PMU_POWER_PD_LPPERI_CNTL_REG  0x600B0108u
#define PMU_RF_PWC_REG                0x600B0154u

#define I2C_ANA_MST_I2C0_CTRL_REG     0x600AF800u
#define I2C_ANA_MST_I2C1_CTRL_REG     0x600AF804u
#define I2C_ANA_MST_ANA_CONF0_REG     0x600AF818u
#define I2C_ANA_MST_ANA_CONF1_REG     0x600AF81Cu
#define I2C_ANA_MST_ANA_CONF2_REG     0x600AF820u

extern uint8_t rom_chip_i2c_readReg(uint8_t block, uint8_t host_id, uint8_t reg_add);
extern void    rom_chip_i2c_writeReg(uint8_t block, uint8_t host_id, uint8_t reg_add, uint8_t data);
extern int     esp_wifi_set_bandwidth(int ifx, int bw);

typedef struct { uint16_t ghz_2g; uint16_t ghz_5g; } wifi_protocols_t;
extern int esp_wifi_set_protocols(int ifx, wifi_protocols_t *protocols);

#define LPPERI_CLK_EN_REG             0x600B2800u
#define LPPERI_RNG_DATA_REG           0x600B2808u

/* MODEM_SYSCON_CLK_CONF1_REG bit masks */
#define WIFI_CLK_CONF1_MASK ( \
    (1u << 0)  | /* WIFIBB_22M */ \
    (1u << 1)  | /* WIFIBB_40M */ \
    (1u << 2)  | /* WIFIBB_44M */ \
    (1u << 3)  | /* WIFIBB_80M */ \
    (1u << 4)  | /* WIFIBB_40X */ \
    (1u << 5)  | /* WIFIBB_80X */ \
    (1u << 6)  | /* WIFIBB_40X1 */ \
    (1u << 7)  | /* WIFIBB_80X1 */ \
    (1u << 8)  | /* WIFIBB_160X1 */ \
    (1u << 9)  | /* WIFIMAC */ \
    (1u << 10)   /* WIFI_APB */ \
)
#define PHY_FE_CLK_CONF1_MASK ( \
    (1u << 13) | /* FE_80M */ \
    (1u << 14) | /* FE_160M */ \
    (1u << 15) | /* FE_CAL_160M */ \
    (1u << 16)   /* FE_APB */ \
)
#define PHY_CAL_CLK_CONF1_MASK (0x1FFu | (1u << 17) | (1u << 18))
#define PHY_CAL_CLK_CONF_MASK  (1u << 28) /* CLK_MODEM_SEC_APB_EN */

#define MODEM_RST_ALL_MASK ( \
    (1u << 8)  | /* RST_WIFIBB */ \
    (1u << 10) | /* RST_WIFIMAC */ \
    (1u << 14) | /* RST_FE */ \
    (1u << 15) | /* RST_BTMAC_APB */ \
    (1u << 16) | /* RST_BTMAC */ \
    (1u << 17) | /* RST_BTBB_APB */ \
    (1u << 18) | /* RST_BTBB */ \
    (1u << 24)   /* RST_ZBMAC */ \
)

/* ============================================================================
 * External Espressif PHY / Wi-Fi / Supplicant Blob Declarations
 * ============================================================================ */

typedef struct { uint8_t params[128]; } esp_phy_init_data_t;
typedef struct { uint8_t version[4]; uint8_t mac[6]; uint8_t opaque[1894]; } esp_phy_calibration_data_t;

extern int  register_chipv7_phy(const esp_phy_init_data_t *init_data,
                                esp_phy_calibration_data_t *cal_data,
                                int cal_mode);
extern void phy_init_param_set(uint8_t param);
extern void phy_bbpll_en_usb(bool en);
extern void phy_wifi_enable_set(uint8_t en);
extern void phy_wakeup_init(void);
extern void phy_close_rf(void);
extern void phy_xpd_tsens(void);
extern void phy_wait_freq_hw_hop_done(void);

typedef struct wpa_crypto_funcs_t {
    uint32_t size;
    uint32_t version;
    void *fn[11];
} wpa_crypto_funcs_t;

struct wifi_osi_funcs_t;
extern const wpa_crypto_funcs_t g_wifi_default_wpa_crypto_funcs;
extern struct wifi_osi_funcs_t g_wifi_osi_funcs;
extern uint64_t g_wifi_feature_caps;

typedef struct {
    void               *osi_funcs;
    wpa_crypto_funcs_t  wpa_crypto_funcs;
    int                 static_rx_buf_num;
    int                 dynamic_rx_buf_num;
    int                 tx_buf_type;
    int                 static_tx_buf_num;
    int                 dynamic_tx_buf_num;
    int                 rx_mgmt_buf_type;
    int                 rx_mgmt_buf_num;
    int                 cache_tx_buf_num;
    int                 csi_enable;
    int                 ampdu_rx_enable;
    int                 ampdu_tx_enable;
    int                 amsdu_tx_enable;
    int                 nvs_enable;
    int                 nano_enable;
    int                 rx_ba_win;
    int                 wifi_task_core_id;
    int                 beacon_max_len;
    int                 mgmt_sbuf_num;
    uint64_t            feature_caps;
    bool                sta_disconnected_pm;
    int                 espnow_max_encrypt_num;
    int                 tx_hetb_queue_num;
    bool                dump_hesigb_enable;
    bool                privacy_enhancements;
    uint8_t             rmac_auto_reset_int;
    int                 magic;
} wifi_init_config_t;

typedef struct { bool capable; bool required; } wifi_pmf_config_t;
typedef struct { uint16_t period; bool protected_keep_alive; } wifi_bss_max_idle_config_t;

typedef struct {
    uint8_t                    ssid[32];
    uint8_t                    password[64];
    uint8_t                    ssid_len;
    uint8_t                    channel;
    int                        authmode;
    uint8_t                    ssid_hidden;
    uint8_t                    max_connection;
    uint16_t                   beacon_interval;
    uint8_t                    csa_count;
    uint8_t                    dtim_period;
    int                        pairwise_cipher;
    bool                       ftm_responder;
    wifi_pmf_config_t          pmf_cfg;
    int                        sae_pwe_h2e;
    uint8_t                    flags;
    wifi_bss_max_idle_config_t bss_max_idle_cfg;
    uint16_t                   gtk_rekey_interval;
} wifi_ap_config_t;

typedef struct {
    int8_t   rssi;
    uint32_t authmode;
    uint8_t  rssi_5g_adjustment;
} wifi_scan_threshold_t;

typedef struct {
    uint8_t               ssid[32];
    uint8_t               password[64];
    uint32_t              scan_method;
    bool                  bssid_set;
    uint8_t               bssid[6];
    uint8_t               channel;
    uint16_t              listen_interval;
    uint32_t              sort_method;
    wifi_scan_threshold_t threshold;
    wifi_pmf_config_t     pmf_cfg;
    uint32_t              bitfield_1;
    uint32_t              sae_pwe_h2e;
    uint32_t              sae_pk_mode;
    uint8_t               failure_retry_cnt;
    uint32_t              bitfield_2;
    uint8_t               sae_h2e_identifier[32];
} wifi_sta_config_t;

typedef union {
    wifi_ap_config_t  ap;
    wifi_sta_config_t sta;
    uint8_t           pad[256];
} wifi_config_t;

typedef struct {
    uint8_t ssid[32];
    uint8_t ssid_len;
    uint8_t bssid[6];
    uint8_t reason;
    int8_t  rssi;
} wifi_event_sta_disconnected_t;

typedef int  (*wifi_rxcb_t)(void *buffer, uint16_t len, void *eb);
typedef void (*wifi_tx_done_cb_t)(uint8_t ifidx, uint8_t *data, uint16_t *data_len, bool tx_status);

extern int  esp_wifi_init_internal(const wifi_init_config_t *config);
extern int  esp_wifi_set_mode(int mode);
extern int  esp_supplicant_init(void);
extern int  esp_wifi_set_tx_done_cb(wifi_tx_done_cb_t cb);
extern int  esp_wifi_internal_reg_rxcb(int ifx, wifi_rxcb_t fn);
extern void esp_wifi_internal_free_rx_buffer(void *eb);
extern int  esp_wifi_internal_tx(int ifx, void *buffer, uint16_t len);
extern int  esp_wifi_set_country_code(const char *country, bool ieee80211d_enabled);
extern int  esp_wifi_set_ps(int type);
extern int  esp_wifi_set_config(int ifx, wifi_config_t *conf);
extern int  esp_wifi_get_config(int ifx, wifi_config_t *conf);
extern int  esp_wifi_start(void);
extern int  esp_wifi_connect_internal(void);
extern int  esp_wifi_internal_set_log_level(int level);
extern int  esp_wifi_internal_set_log_mod(int module, uint32_t submodule, bool enable);
extern int  esp_wifi_set_max_tx_power(int8_t power);
extern uint32_t wifi_rt_dbg_irqs(void);
extern uint32_t wifi_rt_dbg_timers(void);
extern uint32_t wifi_rt_dbg_intmask(void);

/* Exact verified ESP32-C6 PHY Init Data (20 dBm max TX power, from esp-phy) */
static const esp_phy_init_data_t PHY_INIT_DATA_DEFAULT = { .params = {
    0x01, 0x00, 0x50, 0x50, 0x50, 0x50, 0x50, 0x4C, 0x4C, 0x4C, 0x4C, 0x48,
    0x28, 0x28, 0x28, 0x28, 0x4C, 0x4C, 0x4C, 0x4C, 0x48, 0x28, 0x28, 0x28,
    0x28, 0x00, 0x00, 0x00,
    0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF,
    0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF,
    0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF,
    0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF,
    0xFF, 0xFF, 0xFF,
    0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0, 0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,
    0x9B, 0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0
}};

static esp_phy_calibration_data_t g_phy_cal_data;
static uint32_t g_wifi_clk_refcnt = 0;
static uint32_t g_phy_refcnt = 0;
static bool     g_phy_calibrated = false;

/* ============================================================================
 * Early Hardware Init (called from start_wifi.S before esp_app_main)
 * ============================================================================ */

void wifi_hw_early_init(void) {
    /* 1. Disable all 3 Access Permission Management filters (required for Wi-Fi DMA!) */
    REG32(HP_APM_FUNC_CTRL_REG)  = 0u;
    REG32(LP_APM0_FUNC_CTRL_REG) = 0u;
    REG32(LP_APM_FUNC_CTRL_REG)  = 0u;

    /* 2. Disable all watchdogs (TIMG0 + TIMG1 with WDT_CONF_UPDATE_EN! + LP_WDT + SWD) */
    REG32(TIMG0_WDTWPROTECT_REG)   = WDT_WKEY_VALUE;
    REG32(TIMG0_WDTCONFIG0_REG)    = TIMG_WDT_CONF_UPDATE_EN;
    REG32(TIMG0_WDTFEED_REG)       = 1u;
    REG32(TIMG0_WDTWPROTECT_REG)   = 0u;
    REG32(TIMG1_WDTWPROTECT_REG)   = WDT_WKEY_VALUE;
    REG32(TIMG1_WDTCONFIG0_REG)    = TIMG_WDT_CONF_UPDATE_EN;
    REG32(TIMG1_WDTFEED_REG)       = 1u;
    REG32(TIMG1_WDTWPROTECT_REG)   = 0u;
    REG32(LP_WDT_WPROTECT_REG)     = WDT_WKEY_VALUE;
    REG32(LP_WDT_CONFIG0_REG)      = 0u;
    REG32(LP_WDT_FEED_REG)         = (1u << 31);
    REG32(LP_WDT_WPROTECT_REG)     = 0u;
    REG32(LP_WDT_SWD_WPROTECT_REG) = WDT_WKEY_VALUE;
    REG32(LP_WDT_SWD_CONFIG_REG)   = (1u << 30) | (1u << 18); /* SWD_DISABLE | SWD_AUTO_FEED_EN */
    REG32(LP_WDT_SWD_WPROTECT_REG) = 0u;

    /* 3. Install Mask ROM syscall stub table at 0x4087ffd4 */
    wifi_rt_install_rom_syscalls();

    /* 4. Boost HP CPU clock to full 160 MHz (SPLL=480MHz already running from 2nd-stage bootloader) */
    uint32_t sysclk = REG32(PCR_SYSCLK_CONF_REG);
    if (((sysclk >> 16) & 3u) == 1u) {
        uint32_t cpuf = REG32(PCR_CPU_FREQ_CONF_REG);
        cpuf &= ~(0xFFu << 8);
        cpuf &= ~(1u << 16);
        REG32(PCR_CPU_FREQ_CONF_REG) = cpuf;

        uint32_t ahbf = REG32(PCR_AHB_FREQ_CONF_REG);
        ahbf = (ahbf & ~(0xFFu << 8)) | (3u << 8); /* 160/4 = 40 MHz AHB */
        REG32(PCR_AHB_FREQ_CONF_REG) = ahbf;

        ets_update_cpu_frequency(160u);
    } else {
        ets_update_cpu_frequency(40u);
    }

    /* 5. Power up RF peripheral I2C, PMU active regulators/clocks, and modem ICG maps (exact esp-hal rtc::init!) */
    REG32(PMU_RF_PWC_REG) |= (1u << 26) | (1u << 27); /* PERIF_I2C_RSTB | XPD_PERIF_I2C */

    /* Configure PMU HP_ACTIVE power/clock/bias/regulator0 (dbias=25 for 160MHz + RF!) */
    REG32(PMU_HP_ACTIVE_DIG_POWER_REG)   = 0u;
    REG32(PMU_HP_ACTIVE_ICG_FUNC_REG)    = 0xFFFFFFFFu;
    REG32(PMU_HP_ACTIVE_ICG_APB_REG)     = 0xFFFFFFFFu;
    REG32(0x600B0010u)                   = (1u << 27); /* PMU_HP_ACTIVE_SYSCLK: ICG_SYS_CLOCK_EN */
    REG32(PMU_HP_ACTIVE_HP_CK_POWER_REG) = (1u << 28) | (1u << 29) | (1u << 30);
    REG32(PMU_HP_ACTIVE_BIAS_REG)        = (1u << 25);
    REG32(PMU_HP_ACTIVE_XTAL_REG)       |= (1u << 31);
    REG32(PMU_HP_ACTIVE_HP_REG0_REG)     = (REG32(PMU_HP_ACTIVE_HP_REG0_REG) & ~((1u << 16) | (1u << 17) | (0x1FFFu << 19)))
                                         | (1u << 18) | (25u << 27);

    /* pmu_power_domain_force_default(): release force overrides on power domains */
    REG32(PMU_POWER_PD_TOP_CNTL_REG)    &= ~0x3Fu;
    REG32(PMU_POWER_PD_HPAON_CNTL_REG)  &= ~0x3Fu;
    REG32(PMU_POWER_PD_HPCPU_CNTL_REG)  &= ~0x3Fu;
    REG32(PMU_POWER_PD_HPWIFI_CNTL_REG) &= ~0x3Fu;
    REG32(PMU_POWER_PD_LPPERI_CNTL_REG) &= ~0x3Fu;

    /* Tie-high BBPLL + I2C clocks immediately */
    REG32(PMU_IMM_HP_CK_POWER_REG) = (1u << 28) | (1u << 29) | (1u << 30);
    REG32(PMU_IMM_HP_CK_POWER_REG) = (1u << 25);

    /* Configure PMU ACTIVE modem ICG code = 2 and ungate all modem clock domains in ACTIVE+MODEM (0x6) */
    REG32(PMU_HP_ACTIVE_ICG_MODEM_REG) = (REG32(PMU_HP_ACTIVE_ICG_MODEM_REG) & ~(3u << 30)) | (2u << 30);
    REG32(MODEM_SYSCON_CLK_POWER_ST_REG) =
        (6u << 8)  | /* ZB */
        (6u << 12) | /* FE */
        (6u << 16) | /* BT */
        (6u << 20) | /* WIFI */
        (4u << 24) | /* MODEM_PERI (ACTIVE) */
        (6u << 28);  /* MODEM_APB */
    REG32(MODEM_LPCON_CLK_POWER_ST_REG) =
        (6u << 16) | /* WIFIPWR */
        (6u << 20) | /* COEX */
        (6u << 24) | /* I2C_MST */
        (6u << 28);  /* LP_APB */
    REG32(PMU_IMM_MODEM_ICG_REG)    = (1u << 31); /* UPDATE_DIG_ICG_MODEM_EN */
    REG32(PMU_IMM_SLEEP_SYSCLK_REG) = (1u << 28); /* UPDATE_DIG_ICG_SWITCH */

    /* Enable analog I2C master clock & configure REGI2C_DIG_REG (0x6d) per esp-hal rtc::init */
    REG32(MODEM_LPCON_CLK_CONF_REG)    |= (1u << 2);
    REG32(MODEM_LPCON_I2C_MST_CLK_REG) |= (1u << 0);
    rom_chip_i2c_writeReg(0x6du, 0u, 5u,  (uint8_t)(rom_chip_i2c_readReg(0x6du, 0u, 5u)  | 0x80u));
    rom_chip_i2c_writeReg(0x6du, 0u, 7u,  (uint8_t)(rom_chip_i2c_readReg(0x6du, 0u, 7u)  | 0x80u));
    rom_chip_i2c_writeReg(0x6du, 0u, 13u, (uint8_t)(rom_chip_i2c_readReg(0x6du, 0u, 13u) & ~0x0Cu));
    rom_chip_i2c_writeReg(0x6du, 0u, 14u, 128u);

    /* Select Wi-Fi LP clock source = RC_SLOW (div=0) and keep CLK_WIFIPWR_EN permanently ON */
    REG32(MODEM_LPCON_WIFI_LP_CLK_REG) = (1u << 0);
    REG32(MODEM_LPCON_CLK_CONF_REG)   |= (1u << 0);

    /* 6. Enable hardware RNG clock & SYSTIMER Unit0 & HP Core cycle counter */
    REG32(LPPERI_CLK_EN_REG) |= (1u << 24);
    REG32(SYSTIMER_CONF_REG) |= (1u << 30);
    __asm__ volatile (
        "csrw 0x7e0, %0\n"
        "csrw 0x7e1, %0\n"
        "csrw 0x7e2, zero\n"
        : : "r"(1u) : "memory"
    );
}

void wifi_hw_modem_reset(void) {
    uint32_t crit = rtos_crit_enter();
    REG32(MODEM_SYSCON_MODEM_RST_REG) |= MODEM_RST_ALL_MASK;
    REG32(MODEM_SYSCON_MODEM_RST_REG) &= ~MODEM_RST_ALL_MASK;
    rtos_crit_exit(crit);
}

void wifi_hw_clock_enable(void) {
    uint32_t crit = rtos_crit_enter();
    if (g_wifi_clk_refcnt == 0u) {
        REG32(MODEM_SYSCON_CLK_CONF1_REG) |= WIFI_CLK_CONF1_MASK;
        REG32(MODEM_LPCON_CLK_CONF_REG)   |= (1u << 1); /* CLK_COEX_EN */
    }
    g_wifi_clk_refcnt++;
    rtos_crit_exit(crit);
}

void wifi_hw_clock_disable(void) {
    uint32_t crit = rtos_crit_enter();
    if (g_wifi_clk_refcnt > 0u) {
        g_wifi_clk_refcnt--;
        if (g_wifi_clk_refcnt == 0u) {
            REG32(MODEM_SYSCON_CLK_CONF1_REG) &= ~WIFI_CLK_CONF1_MASK;
            REG32(MODEM_LPCON_CLK_CONF_REG)   &= ~(1u << 1);
        }
    }
    rtos_crit_exit(crit);
}

static void enable_phy_clocks(bool en) {
    uint32_t crit = rtos_crit_enter();
    if (en) {
        /* FE clocks are set once and kept ON (matches esp-phy phy_clocks_ll_esp32c6.rs) */
        REG32(MODEM_SYSCON_CLK_CONF1_REG)  |= PHY_FE_CLK_CONF1_MASK;
        REG32(MODEM_LPCON_CLK_CONF_REG)    |= (1u << 2); /* CLK_I2C_MST_EN */
        REG32(MODEM_LPCON_I2C_MST_CLK_REG) |= (1u << 0); /* CLK_I2C_MST_SEL_160M */
    } else {
        REG32(MODEM_LPCON_CLK_CONF_REG)    &= ~(1u << 2);
        REG32(MODEM_LPCON_I2C_MST_CLK_REG) &= ~(1u << 0);
    }
    rtos_crit_exit(crit);
}

void wifi_hw_phy_enable(void) {
    if (g_phy_refcnt == 0u) {
        enable_phy_clocks(true);

        /* Enable PHY calibration clocks */
        uint32_t crit = rtos_crit_enter();
        REG32(MODEM_SYSCON_CLK_CONF_REG)  |= PHY_CAL_CLK_CONF_MASK;
        REG32(MODEM_SYSCON_CLK_CONF1_REG) |= PHY_CAL_CLK_CONF1_MASK;
        rtos_crit_exit(crit);

        if (!g_phy_calibrated) {
            ets_printf("[PHY] calibrating chipv7_phy... sysclk=0x%x pmu_wifi=0x%x mc0=0x%x mc1=0x%x lp=0x%x\n",
                       (unsigned)REG32(PCR_SYSCLK_CONF_REG),
                       (unsigned)REG32(PMU_POWER_PD_HPWIFI_CNTL_REG),
                       (unsigned)REG32(MODEM_SYSCON_CLK_CONF_REG),
                       (unsigned)REG32(MODEM_SYSCON_CLK_CONF1_REG),
                       (unsigned)REG32(MODEM_LPCON_CLK_CONF_REG));
            phy_init_param_set(1u);
            phy_bbpll_en_usb(true);
            memset(&g_phy_cal_data, 0, sizeof(g_phy_cal_data));
            int cal_rc = register_chipv7_phy(&PHY_INIT_DATA_DEFAULT, &g_phy_cal_data, 2 /* PHY_RF_CAL_FULL */);
            ets_printf("[PHY] register_chipv7_phy rc=%d\n", cal_rc);
            g_phy_calibrated = true;
        } else {
            phy_wakeup_init();
        }
        phy_wifi_enable_set(1u);
        ets_printf("[PHY] phy_wifi_enable_set(1) done\n");
    }
    g_phy_refcnt++;
}

void wifi_hw_phy_disable(void) {
    if (g_phy_refcnt == 0u) return;
    phy_wifi_enable_set(0u);
    g_phy_refcnt--;
    if (g_phy_refcnt == 0u) {
        phy_close_rf();
        phy_xpd_tsens();
        phy_wait_freq_hw_hop_done();
        enable_phy_clocks(false);
    }
}

uint32_t wifi_hw_random32(void) {
    static uint32_t mix = 0x9E3779B9u;
    uint32_t hw = REG32(LPPERI_RNG_DATA_REG);
    uint32_t cyc;
    __asm__ volatile ("csrr %0, 0x7e2" : "=r"(cyc));
    mix ^= hw ^ (cyc * 0x85EBCA6Bu);
    mix = (mix << 13) | (mix >> 19);
    return mix ^ hw;
}

int wifi_hw_read_mac(uint8_t *mac, unsigned int type) {
    if (!mac) return -1;
    uint8_t tmp[8];
    ets_efuse_get_mac(tmp);
    memcpy(mac, tmp, 6u);
    if (type == 1u) { /* WIFI_IF_AP */
        mac[5] = (uint8_t)(mac[5] + 1u);
    }
    return 0;
}

/* ============================================================================
 * Raw 802.3 Ethernet RX Ring Buffer & TX Path
 * ============================================================================ */

#define RX_RING_SLOTS 12u
#define RX_FRAME_MAX  1536u

typedef struct {
    uint16_t len;
    uint8_t  data[RX_FRAME_MAX];
} RxFrameSlot;

static RxFrameSlot g_rx_ring[RX_RING_SLOTS];
static volatile uint32_t g_rx_head = 0;
static volatile uint32_t g_rx_tail = 0;
static volatile uint32_t g_rx_count = 0;
static volatile uint32_t g_rx_total = 0;
static volatile uint32_t g_rx_drops = 0;
static volatile uint32_t g_tx_total = 0;
static volatile uint32_t g_tx_inflight = 0;

static volatile bool     g_sta_mode = false;
static volatile uint32_t g_active_ifx = 1u; /* 0 = WIFI_IF_STA, 1 = WIFI_IF_AP */
static volatile bool     g_ap_started = false;
static volatile bool     g_sta_started = false;
static volatile bool     g_sta_connected = false;
static volatile bool     g_sta_reconnect_needed = false;
static volatile uint32_t g_sta_count = 0;
static uint64_t          g_last_reconnect_ms = 0;
static uint8_t           g_active_mac[6];

/* Wi-Fi Event IDs from esp_wifi_types_generic.h */
#define WIFI_EVENT_STA_START           2
#define WIFI_EVENT_STA_STOP            3
#define WIFI_EVENT_STA_CONNECTED       4
#define WIFI_EVENT_STA_DISCONNECTED    5
#define WIFI_EVENT_AP_START            12
#define WIFI_EVENT_AP_STOP             13
#define WIFI_EVENT_AP_STACONNECTED     14
#define WIFI_EVENT_AP_STADISCONNECTED  15

void wifi_rt_on_event(int32_t event_id, const void *event_data, size_t event_data_size) {
    if (event_id == WIFI_EVENT_AP_START) {
        g_ap_started = true;
        ets_printf("[WIFI] AP_START (MAC %02x:%02x:%02x:%02x:%02x:%02x)\n",
                   g_active_mac[0], g_active_mac[1], g_active_mac[2],
                   g_active_mac[3], g_active_mac[4], g_active_mac[5]);
    } else if (event_id == WIFI_EVENT_AP_STOP) {
        g_ap_started = false;
        g_sta_count = 0;
        ets_printf("[WIFI] AP_STOP\n");
    } else if (event_id == WIFI_EVENT_AP_STACONNECTED) {
        g_sta_count++;
        ets_printf("[WIFI] AP_STACONNECTED (total=%u)\n", (unsigned)g_sta_count);
    } else if (event_id == WIFI_EVENT_AP_STADISCONNECTED) {
        if (g_sta_count > 0u) g_sta_count--;
        ets_printf("[WIFI] AP_STADISCONNECTED (total=%u)\n", (unsigned)g_sta_count);
    } else if (event_id == WIFI_EVENT_STA_START) {
        g_sta_started = true;
        ets_printf("[WIFI] STA_START (MAC %02x:%02x:%02x:%02x:%02x:%02x)\n",
                   g_active_mac[0], g_active_mac[1], g_active_mac[2],
                   g_active_mac[3], g_active_mac[4], g_active_mac[5]);
    } else if (event_id == WIFI_EVENT_STA_STOP) {
        g_sta_started = false;
        g_sta_connected = false;
        ets_printf("[WIFI] STA_STOP\n");
    } else if (event_id == WIFI_EVENT_STA_CONNECTED) {
        g_sta_connected = true;
        g_sta_reconnect_needed = false;
        ets_printf("[WIFI] STA_ASSOCIATED!\n");
    } else if (event_id == WIFI_EVENT_STA_DISCONNECTED) {
        g_sta_connected = false;
        g_sta_reconnect_needed = true;
        uint32_t reason = 0u;
        if (event_data && event_data_size >= sizeof(wifi_event_sta_disconnected_t)) {
            reason = ((const wifi_event_sta_disconnected_t *)event_data)->reason;
        }
        ets_printf("[WIFI] STA_DISCONNECTED reason=%u\n", (unsigned)reason);
    }
}

WIFI_RT_IRAM static void wifi_tx_done_cb(uint8_t ifidx, uint8_t *data, uint16_t *data_len, bool tx_status) {
    (void)ifidx; (void)data; (void)data_len; (void)tx_status;
    if (g_tx_inflight > 0u) g_tx_inflight--;
}

/* CRITICAL LOCKING RULE: NEVER call esp_wifi_internal_free_rx_buffer inside crit section! */
static int wifi_rx_cb_ap(void *buffer, uint16_t len, void *eb) {
    if (!buffer || len == 0u || len > RX_FRAME_MAX) {
        if (eb) esp_wifi_internal_free_rx_buffer(eb);
        return 0;
    }

    uint32_t crit = rtos_crit_enter();
    bool stored = false;
    if (g_rx_count < RX_RING_SLOTS) {
        uint32_t idx = g_rx_tail;
        g_rx_ring[idx].len = len;
        memcpy(g_rx_ring[idx].data, buffer, len);
        g_rx_tail = (idx + 1u) % RX_RING_SLOTS;
        g_rx_count++;
        g_rx_total++;
        stored = true;
    } else {
        g_rx_drops++;
    }
    rtos_crit_exit(crit);

    if (eb) esp_wifi_internal_free_rx_buffer(eb);
    return stored ? 0 : 0x101 /* ESP_ERR_NO_MEM */;
}

uint32_t wifi_rt_poll_rx(uint8_t *dst, uint32_t max_len) {
    if (!dst || max_len == 0u) return 0u;
    uint32_t crit = rtos_crit_enter();
    if (g_rx_count == 0u) {
        rtos_crit_exit(crit);
        return 0u;
    }
    uint32_t idx = g_rx_head;
    uint32_t len = g_rx_ring[idx].len;
    if (len > max_len) len = max_len;
    memcpy(dst, g_rx_ring[idx].data, len);
    g_rx_head = (idx + 1u) % RX_RING_SLOTS;
    g_rx_count--;
    rtos_crit_exit(crit);
    return len;
}

uint32_t wifi_rt_send_tx(const uint8_t *frame, uint32_t len) {
    bool link_up = g_sta_mode ? g_sta_connected : g_ap_started;
    if (!link_up || !frame || len < 14u || len > RX_FRAME_MAX) return 0u;
    /* esp_wifi_internal_tx copies frame synchronously before returning */
    int rc = esp_wifi_internal_tx((int)g_active_ifx, (void *)(uintptr_t)frame, (uint16_t)len);
    if (rc == 0) {
        g_tx_inflight++;
        g_tx_total++;
        return 1u;
    }
    return 0u;
}

void wifi_rt_get_mac(uint8_t *mac6) {
    if (!mac6) return;
    wifi_hw_read_mac(mac6, g_active_ifx);
}

uint32_t wifi_rt_status(void) {
    bool link_up = g_sta_mode ? g_sta_connected : g_ap_started;
    uint32_t st = link_up ? WIFI_RT_STATUS_AP_STARTED : 0u;
    if (g_sta_mode) st |= WIFI_RT_STATUS_STA_MODE;
    uint32_t cnt = g_sta_mode ? (g_sta_connected ? 1u : 0u) : g_sta_count;
    st |= ((cnt & 0xFFu) << WIFI_RT_STATUS_STA_SHIFT);
    return st;
}

void wifi_rt_poll_reconnect(void) {
    if (!g_sta_mode || g_sta_connected || !g_sta_reconnect_needed) return;
    uint64_t now = wifi_rt_now_ms();
    if (now >= g_last_reconnect_ms + 2500ull) {
        g_last_reconnect_ms = now;
        g_sta_reconnect_needed = false;
        ets_printf("[WIFI] STA reconnecting...\n");
        (void)esp_wifi_connect_internal();
    }
}

uint32_t wifi_rt_rx_drops(void) { return g_rx_drops; }
uint32_t wifi_rt_tx_count(void) { return g_tx_total; }
uint32_t wifi_rt_rx_count(void) { return g_rx_total; }

/* ============================================================================
 * Shared Wi-Fi Blob Init + SoftAP & STA Bringup Entry Points
 * ============================================================================ */

static int32_t wifi_rt_init_core(void) {
    ets_printf("[WIFI] step1: start scheduler\n");
    rtos_start_scheduler();

    ets_printf("[WIFI] step2: modem reset\n");
    wifi_hw_modem_reset();

    ets_printf("[WIFI] step3: esp_wifi_init_internal (heap=%u)\n", (unsigned)wifi_rt_free_heap());
    g_wifi_feature_caps = 0ull; /* WPA/WPA2/OPEN (no WPA3 SAE stack overhead) */
    wifi_init_config_t cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.osi_funcs              = &g_wifi_osi_funcs;
    cfg.wpa_crypto_funcs       = g_wifi_default_wpa_crypto_funcs;
    cfg.static_rx_buf_num      = 4;
    cfg.dynamic_rx_buf_num     = 12;
    cfg.tx_buf_type            = 1; /* dynamic */
    cfg.static_tx_buf_num      = 0;
    cfg.dynamic_tx_buf_num     = 12;
    cfg.rx_mgmt_buf_type       = 0; /* static */
    cfg.rx_mgmt_buf_num        = 5;
    cfg.cache_tx_buf_num       = 0;
    cfg.csi_enable             = 0;
    cfg.ampdu_rx_enable        = 0;
    cfg.ampdu_tx_enable        = 0;
    cfg.amsdu_tx_enable        = 0;
    cfg.nvs_enable             = 0;
    cfg.nano_enable            = 0;
    cfg.rx_ba_win              = 0;
    cfg.wifi_task_core_id      = 0;
    cfg.beacon_max_len         = 752;
    cfg.mgmt_sbuf_num          = 8;
    cfg.feature_caps           = g_wifi_feature_caps;
    cfg.sta_disconnected_pm    = false;
    cfg.espnow_max_encrypt_num = 0;
    cfg.tx_hetb_queue_num      = 3;
    cfg.dump_hesigb_enable     = false;
    cfg.privacy_enhancements   = false;
    cfg.rmac_auto_reset_int    = 0;
    cfg.magic                  = 0x1F2F3F4F;

    int rc = esp_wifi_init_internal(&cfg);
    (void)esp_wifi_internal_set_log_level(2); /* WIFI_LOG_WARN */
    if (rc != 0) { ets_printf("[WIFI ERR] init_internal=%d\n", rc); return rc; }

    rc = esp_wifi_set_mode(0 /* WIFI_MODE_NULL */);
    if (rc != 0) { ets_printf("[WIFI ERR] set_mode(NULL)=%d\n", rc); return rc; }

    ets_printf("[WIFI] step4: supplicant_init\n");
    rc = esp_supplicant_init();
    if (rc != 0) { ets_printf("[WIFI ERR] supplicant_init=%d\n", rc); return rc; }

    rc = esp_wifi_set_tx_done_cb(wifi_tx_done_cb);
    if (rc != 0) { ets_printf("[WIFI ERR] set_tx_done_cb=%d\n", rc); return rc; }

    rc = esp_wifi_internal_reg_rxcb(0 /* WIFI_IF_STA */, wifi_rx_cb_ap);
    if (rc != 0) { ets_printf("[WIFI ERR] reg_rxcb(STA)=%d\n", rc); return rc; }

    rc = esp_wifi_internal_reg_rxcb(1 /* WIFI_IF_AP */, wifi_rx_cb_ap);
    if (rc != 0) { ets_printf("[WIFI ERR] reg_rxcb(AP)=%d\n", rc); return rc; }

    /* Extra clock refcount so blob doze never gates MAC/BB clocks while Wi-Fi is running */
    wifi_hw_clock_enable();

    (void)esp_wifi_set_country_code("01", true);
    (void)esp_wifi_set_ps(0 /* WIFI_PS_NONE */);
    return 0;
}

int32_t wifi_rt_init_ap(const uint8_t *ssid, uint32_t ssid_len,
                        const uint8_t *pass, uint32_t pass_len,
                        uint32_t channel) {
    if (!ssid || ssid_len == 0u || ssid_len > 32u) return -1;
    if (channel < 1u || channel > 13u) channel = 1u;

    g_sta_mode = false;
    g_active_ifx = 1u;
    g_ap_started = false;
    wifi_hw_read_mac(g_active_mac, 1u);

    int rc = wifi_rt_init_core();
    if (rc != 0) return rc;

    rc = esp_wifi_set_mode(2 /* WIFI_MODE_AP */);
    if (rc != 0) { ets_printf("[WIFI ERR] set_mode(AP)=%d\n", rc); return rc; }

    wifi_config_t wcfg;
    memset(&wcfg, 0, sizeof(wcfg));
    memcpy(wcfg.ap.ssid, ssid, ssid_len);
    wcfg.ap.ssid_len        = (uint8_t)ssid_len;
    wcfg.ap.channel         = (uint8_t)channel;
    wcfg.ap.max_connection  = 4u;
    wcfg.ap.beacon_interval = 100u;
    wcfg.ap.dtim_period     = 1u;
    wcfg.ap.csa_count       = 3u;
    if (pass && pass_len >= 8u && pass_len < 64u) {
        memcpy(wcfg.ap.password, pass, pass_len);
        wcfg.ap.authmode        = 3; /* WIFI_AUTH_WPA2_PSK */
        wcfg.ap.pairwise_cipher = 4; /* WIFI_CIPHER_TYPE_CCMP */
    } else {
        wcfg.ap.authmode        = 0; /* WIFI_AUTH_OPEN */
        wcfg.ap.pairwise_cipher = 0; /* WIFI_CIPHER_TYPE_NONE */
    }

    rc = esp_wifi_set_config(1 /* WIFI_IF_AP */, &wcfg);
    if (rc != 0) { ets_printf("[WIFI ERR] set_config(AP)=%d\n", rc); return rc; }

    wifi_protocols_t protos = { .ghz_2g = (1u | 2u | 4u), .ghz_5g = 0u }; /* 11B | 11G | 11N */
    rc = esp_wifi_set_protocols(1 /* WIFI_IF_AP */, &protos);
    int rc_bw = esp_wifi_set_bandwidth(1 /* WIFI_IF_AP */, 1 /* WIFI_BW_HT20 */);
    ets_printf("[WIFI] set_protocols rc=%d set_bw(HT20) rc=%d\n", rc, rc_bw);

    ets_printf("[WIFI] step5: esp_wifi_start (heap=%u)\n", (unsigned)wifi_rt_free_heap());
    rc = esp_wifi_start();
    ets_printf("[WIFI] esp_wifi_start rc=%d\n", rc);
    if (rc != 0) { ets_printf("[WIFI ERR] start=%d\n", rc); return rc; }

    uint64_t t0 = wifi_rt_now_ms();
    while (!g_ap_started && (wifi_rt_now_ms() - t0) < 2000ull) {
        rtos_delay_ms(10u);
    }
    (void)esp_wifi_set_max_tx_power(68); /* 17 dBm: clean, high-SNR SoftAP beacon */
    return g_ap_started ? 0 : -2;
}

int32_t wifi_rt_init_sta(const uint8_t *ssid, uint32_t ssid_len,
                         const uint8_t *pass, uint32_t pass_len) {
    if (!ssid || ssid_len == 0u || ssid_len > 32u) return -1;
    if (pass_len >= 64u) return -1;

    g_sta_mode = true;
    g_active_ifx = 0u;
    g_sta_started = false;
    g_sta_connected = false;
    g_sta_reconnect_needed = false;
    wifi_hw_read_mac(g_active_mac, 0u);

    int rc = wifi_rt_init_core();
    if (rc != 0) return rc;

    rc = esp_wifi_set_mode(1 /* WIFI_MODE_STA */);
    if (rc != 0) { ets_printf("[WIFI ERR] set_mode(STA)=%d\n", rc); return rc; }

    wifi_config_t wcfg;
    memset(&wcfg, 0, sizeof(wcfg));
    memcpy(wcfg.sta.ssid, ssid, ssid_len);
    if (pass && pass_len > 0u) {
        memcpy(wcfg.sta.password, pass, pass_len);
    }
    wcfg.sta.scan_method          = 1u; /* WIFI_ALL_CHANNEL_SCAN */
    wcfg.sta.sort_method          = 0u; /* WIFI_CONNECT_AP_BY_SIGNAL */
    wcfg.sta.threshold.rssi       = -99;
    wcfg.sta.threshold.authmode   = (pass && pass_len >= 8u) ? 2u /* WPA_PSK+ */ : 0u /* OPEN */;
    wcfg.sta.pmf_cfg.capable      = true;
    wcfg.sta.pmf_cfg.required     = false;
    wcfg.sta.sae_pwe_h2e          = 2u; /* WPA3_SAE_PWE_BOTH */
    wcfg.sta.failure_retry_cnt    = 5u;

    rc = esp_wifi_set_config(0 /* WIFI_IF_STA */, &wcfg);
    if (rc != 0) { ets_printf("[WIFI ERR] set_config(STA)=%d\n", rc); return rc; }

    wifi_protocols_t protos = { .ghz_2g = (1u | 2u | 4u), .ghz_5g = 0u }; /* 11B | 11G | 11N */
    rc = esp_wifi_set_protocols(0 /* WIFI_IF_STA */, &protos);
    int rc_bw = esp_wifi_set_bandwidth(0 /* WIFI_IF_STA */, 1 /* WIFI_BW_HT20 */);
    ets_printf("[WIFI] STA set_protocols rc=%d set_bw(HT20) rc=%d\n", rc, rc_bw);

    ets_printf("[WIFI] step5: esp_wifi_start(STA) (heap=%u)\n", (unsigned)wifi_rt_free_heap());
    rc = esp_wifi_start();
    if (rc != 0) { ets_printf("[WIFI ERR] start=%d\n", rc); return rc; }

    uint64_t t0 = wifi_rt_now_ms();
    while (!g_sta_started && (wifi_rt_now_ms() - t0) < 3000ull) {
        rtos_delay_ms(10u);
    }
    (void)esp_wifi_set_ps(0 /* WIFI_PS_NONE: keep STA radio 100% awake, zero DTIM jitter! */);
    (void)esp_wifi_set_max_tx_power(68); /* 17 dBm */

    ets_printf("[WIFI] step6: connecting to AP...\n");
    rc = esp_wifi_connect_internal();
    if (rc != 0) { ets_printf("[WIFI ERR] connect=%d\n", rc); return rc; }

    uint64_t tc = wifi_rt_now_ms();
    uint32_t retries = 0u;
    while (!g_sta_connected && (wifi_rt_now_ms() - tc) < 15000ull) {
        if (g_sta_reconnect_needed && retries < 3u) {
            g_sta_reconnect_needed = false;
            retries++;
            rtos_delay_ms(500u);
            ets_printf("[WIFI] STA retry #%u...\n", (unsigned)retries);
            (void)esp_wifi_connect_internal();
        }
        rtos_delay_ms(20u);
    }
    if (g_sta_connected) {
        (void)esp_wifi_set_ps(0 /* WIFI_PS_NONE */);
    }
    return g_sta_connected ? 0 : -3;
}
