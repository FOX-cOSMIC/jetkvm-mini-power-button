/* What the firmware uses of ESP-IDF, FreeRTOS and NimBLE, for this computer.
 * sim.c does the work. build.sh puts this file in place of every header of
 * ESP-IDF that the firmware includes. */
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

/* Debian 12 does not have it yet. */
static inline size_t fake_strlcpy(char *to, const char *from, size_t size)
{
    const size_t length = strlen(from), part = length < size ? length : size - 1;
    if (size > 0) { memcpy(to, from, part); to[part] = '\0'; }
    return length;
}
#undef strlcpy
#define strlcpy fake_strlcpy

/* ---- Errors and logs ---- */
typedef int esp_err_t;
enum { ESP_OK = 0, ESP_FAIL = -1, ESP_ERR_NO_MEM = 0x101, ESP_ERR_INVALID_STATE = 0x103,
       ESP_ERR_NVS_NOT_FOUND = 0x1102 };
#define ESP_LOGI(tag, ...) fake_log(tag, __VA_ARGS__)
#define ESP_LOGW(tag, ...) fake_log(tag, __VA_ARGS__)
#define ESP_LOGE(tag, ...) fake_log(tag, __VA_ARGS__)
void fake_log(const char *tag, const char *format, ...) __attribute__((format(printf, 2, 3)));
#define ESP_RETURN_ON_ERROR(x, tag, ...) \
    do { esp_err_t e_ = (x); if (e_ != ESP_OK) { ESP_LOGE(tag, __VA_ARGS__); return e_; } } while (0)
#define ESP_RETURN_ON_FALSE(good, error, tag, ...) \
    do { if (!(good)) { ESP_LOGE(tag, __VA_ARGS__); return error; } } while (0)

/* ---- Tasks and time ---- */
typedef struct fake_task *TaskHandle_t;
typedef struct fake_sem *SemaphoreHandle_t;
typedef void (*TaskFunction_t)(void *);
typedef uint32_t TickType_t;
#define portMAX_DELAY 0xFFFFFFFFU
#define pdMS_TO_TICKS(ms) ((TickType_t)(ms))
enum { pdFALSE = 0, pdTRUE = 1, pdPASS = 1 };
int xTaskCreate(TaskFunction_t run, const char *name, uint32_t stack, void *arg, unsigned priority, TaskHandle_t *out);
void vTaskDelete(TaskHandle_t task);
void vTaskDelay(TickType_t ms);
void xTaskNotifyGive(TaskHandle_t task);
uint32_t ulTaskNotifyTake(int clear, TickType_t ms);
SemaphoreHandle_t xSemaphoreCreateMutex(void);
SemaphoreHandle_t xSemaphoreCreateBinary(void);
int xSemaphoreTake(SemaphoreHandle_t sem, TickType_t ms);
int xSemaphoreGive(SemaphoreHandle_t sem);
#define uxTaskGetStackHighWaterMark(task) 0U
#define esp_get_free_heap_size() 0U
#define heap_caps_get_free_size(caps) 100000U
#define heap_caps_get_minimum_free_size(caps) 0U

typedef struct fake_timer *esp_timer_handle_t;
typedef struct { void (*callback)(void *); void *arg; const char *name; } esp_timer_create_args_t;
int64_t esp_timer_get_time(void);
esp_err_t esp_timer_create(const esp_timer_create_args_t *args, esp_timer_handle_t *out);
esp_err_t esp_timer_start_once(esp_timer_handle_t timer, uint64_t us);
esp_err_t esp_timer_stop(esp_timer_handle_t timer);
bool esp_timer_is_active(esp_timer_handle_t timer);
void esp_restart(void) __attribute__((noreturn));
void esp_system_abort(const char *why) __attribute__((noreturn));
uint32_t esp_random(void);

/* ---- Pins and flash ---- */
typedef struct { uint64_t pin_bit_mask; int mode, pull_down_en; } gpio_config_t;
enum { GPIO_MODE_OUTPUT = 2, GPIO_PULLDOWN_ENABLE = 1 };
esp_err_t gpio_config(const gpio_config_t *config);
esp_err_t gpio_set_level(int pin, uint32_t level);
esp_err_t gpio_set_direction(int pin, int mode);
esp_err_t gpio_hold_en(int pin);
esp_err_t gpio_hold_dis(int pin);

typedef int nvs_handle_t;
typedef enum { NVS_READONLY, NVS_READWRITE } nvs_open_mode_t;
esp_err_t nvs_open(const char *space, nvs_open_mode_t mode, nvs_handle_t *out);
void nvs_close(nvs_handle_t nvs);
esp_err_t nvs_commit(nvs_handle_t nvs);
esp_err_t nvs_set_blob(nvs_handle_t nvs, const char *key, const void *data, size_t length);
esp_err_t nvs_get_blob(nvs_handle_t nvs, const char *key, void *data, size_t *length);
esp_err_t nvs_erase_key(nvs_handle_t nvs, const char *key);

/* ---- Signatures: any mixing function will do here ---- */
typedef int psa_status_t;
typedef int psa_key_id_t;
typedef int psa_key_attributes_t;
#define PSA_SUCCESS 0
#define PSA_KEY_ATTRIBUTES_INIT 0
#define PSA_KEY_TYPE_HMAC 0
#define PSA_KEY_USAGE_SIGN_MESSAGE 0
#define PSA_ALG_SHA_256 0
#define PSA_ALG_HMAC(hash) (hash)
#define psa_set_key_type(attributes, x) (void)(attributes)
#define psa_set_key_usage_flags(attributes, x) (void)(attributes)
#define psa_set_key_algorithm(attributes, x) (void)(attributes)
psa_status_t psa_crypto_init(void);
psa_status_t psa_import_key(const psa_key_attributes_t *attributes, const uint8_t *key, size_t length, psa_key_id_t *out);
psa_status_t psa_mac_compute(psa_key_id_t id, int algorithm, const uint8_t *in, size_t length,
                             uint8_t *mac, size_t size, size_t *mac_length);
psa_status_t psa_destroy_key(psa_key_id_t id);
psa_status_t psa_generate_random(uint8_t *out, size_t length);

/* ---- NimBLE; the numbers are the real ones ---- */
#define CONFIG_BT_NIMBLE_MAX_CONNECTIONS 3
#define BLE_HS_CONN_HANDLE_NONE 0xFFFF
#define BLE_HS_FOREVER INT32_MAX
#define BLE_HS_ERR_ATT_BASE 0x100
#define BLE_HS_HCI_ERR(x) (0x200 + (x))
enum { BLE_HS_EAGAIN = 1, BLE_HS_EALREADY = 2, BLE_HS_ENOENT = 5, BLE_HS_ENOTCONN = 7, BLE_HS_EBADDATA = 10, BLE_HS_ETIMEOUT = 13,
       BLE_HS_EDONE = 14, BLE_HS_EUNKNOWN = 17 };
enum { BLE_ERR_CONN_SPVN_TMO = 0x08, BLE_ERR_REM_USER_CONN_TERM = 0x13, BLE_ERR_CONN_ESTABLISHMENT = 0x3E };
enum { BLE_ATT_ERR_INSUFFICIENT_ENC = 0x0F, BLE_ATT_ERR_INSUFFICIENT_RES = 0x11 };

typedef struct { uint8_t type; uint8_t val[6]; } ble_addr_t;
typedef struct { uint8_t type; } ble_uuid_t;
typedef struct { ble_uuid_t u; uint8_t value[16]; } ble_uuid128_t;
#define BLE_UUID128_INIT(...) { .u = { 128 }, .value = { __VA_ARGS__ } }
#define BLE_GATT_DSC_CLT_CFG_UUID16 0x2902
int ble_uuid_cmp(const ble_uuid_t *a, const ble_uuid_t *b);
uint16_t ble_uuid_u16(const ble_uuid_t *uuid);

struct os_mbuf { uint16_t len; uint8_t data[32]; };
#define OS_MBUF_PKTLEN(om) ((om)->len)
int ble_hs_mbuf_to_flat(const struct os_mbuf *om, void *flat, uint16_t max, uint16_t *length);
int os_mbuf_append(struct os_mbuf *om, const void *data, uint16_t length);

struct ble_hs_settings {
    void (*sync_cb)(void);
    void *reset_cb, *gatts_register_cb, *store_read_cb, *store_write_cb, *store_delete_cb, *store_status_cb;
    uint8_t sm_io_cap, sm_sc, sm_bonding, sm_mitm, sm_our_key_dist, sm_their_key_dist;
};
#define BLE_HS_IO_NO_INPUT_OUTPUT 3
#define ble_hs_cfg (*fake_ble_hs_cfg()) /* each device has its own */
struct ble_hs_settings *fake_ble_hs_cfg(void);
int ble_hs_synced(void);
int ble_hs_util_ensure_addr(int prefer_random);
int ble_hs_id_infer_auto(int privacy, uint8_t *type);
esp_err_t nimble_port_init(void);
esp_err_t nimble_port_deinit(void);
int nimble_port_stop(void);
void nimble_port_run(void);
void nimble_port_freertos_init(TaskFunction_t host_task);
void nimble_port_freertos_deinit(void);
struct ble_npl_event { void (*fn)(struct ble_npl_event *event); void *arg; };
struct ble_npl_eventq *nimble_port_get_dflt_eventq(void);
void ble_npl_event_init(struct ble_npl_event *event, void (*fn)(struct ble_npl_event *event), void *arg);
void ble_npl_eventq_put(struct ble_npl_eventq *queue, struct ble_npl_event *event);
esp_err_t jetkvm_c5_wifi_bt_acquire(void);
void jetkvm_c5_wifi_bt_release(void);

/* the board's side */
struct ble_gatt_access_ctxt { struct os_mbuf *om; };
struct ble_gatt_chr_def {
    const ble_uuid_t *uuid;
    int (*access_cb)(uint16_t conn, uint16_t attr, struct ble_gatt_access_ctxt *ctxt, void *arg);
    void *arg;
    uint16_t flags;
    uint8_t min_key_size;
};
struct ble_gatt_svc_def { uint8_t type; const ble_uuid_t *uuid; const struct ble_gatt_chr_def *characteristics; };
enum { BLE_GATT_SVC_TYPE_PRIMARY = 1, BLE_GATT_CHR_F_READ = 0x2, BLE_GATT_CHR_F_WRITE = 0x8, BLE_GATT_CHR_F_WRITE_ENC = 0x1000 };
int ble_gatts_count_cfg(const struct ble_gatt_svc_def *services);
int ble_gatts_add_svcs(const struct ble_gatt_svc_def *services);
int ble_svc_gap_device_name_set(const char *name);
void ble_svc_gap_init(void);
void ble_svc_gatt_init(void);

/* connections */
enum { BLE_GAP_EVENT_CONNECT = 0, BLE_GAP_EVENT_DISCONNECT = 1, BLE_GAP_EVENT_DISC = 7, BLE_GAP_EVENT_DISC_COMPLETE = 8,
       BLE_GAP_EVENT_ADV_COMPLETE = 9, BLE_GAP_EVENT_ENC_CHANGE = 10, BLE_GAP_EVENT_NOTIFY_RX = 12 };
struct ble_gap_conn_desc { uint16_t conn_handle; };
struct ble_gap_event {
    uint8_t type;
    union {
        struct { int status; uint16_t conn_handle; } connect;
        struct { int reason; struct ble_gap_conn_desc conn; } disconnect;
        struct { int status; uint16_t conn_handle; } enc_change;
        struct { struct os_mbuf *om; uint16_t attr_handle, conn_handle; } notify_rx;
        struct { ble_addr_t addr; int8_t rssi; uint8_t length_data; const uint8_t *data; } disc;
    };
};
typedef int ble_gap_event_fn(struct ble_gap_event *event, void *arg);
struct ble_gap_conn_params {
    uint16_t scan_itvl, scan_window, itvl_min, itvl_max, latency, supervision_timeout, min_ce_len, max_ce_len;
};
int ble_gap_connect(uint8_t own, const ble_addr_t *peer, int32_t ms, const struct ble_gap_conn_params *params,
                    ble_gap_event_fn *cb, void *arg);
int ble_gap_conn_cancel(void);
int ble_gap_conn_active(void);
int ble_gap_terminate(uint16_t conn, uint8_t reason);
int ble_gap_security_initiate(uint16_t conn);

/* advertising and searching */
struct ble_hs_adv_fields {
    uint8_t flags;
    const ble_uuid128_t *uuids128;
    uint8_t num_uuids128, uuids128_is_complete;
    const uint8_t *svc_data_uuid16, *mfg_data;
    uint8_t svc_data_uuid16_len, mfg_data_len;
};
enum { BLE_HS_ADV_F_DISC_GEN = 2, BLE_HS_ADV_F_BREDR_UNSUP = 4, BLE_GAP_CONN_MODE_UND = 2, BLE_GAP_DISC_MODE_GEN = 2 };
#define BLE_GAP_ADV_ITVL_MS(ms) ((ms) * 1000 / 625)
struct ble_gap_adv_params { uint8_t conn_mode, disc_mode; uint16_t itvl_min, itvl_max; };
struct ble_gap_disc_params { uint16_t itvl, window; };
int ble_gap_adv_set_fields(const struct ble_hs_adv_fields *fields);
int ble_gap_adv_start(uint8_t own, const ble_addr_t *direct, int32_t ms, const struct ble_gap_adv_params *params,
                      ble_gap_event_fn *cb, void *arg);
int ble_gap_adv_stop(void);
int ble_gap_adv_active(void);
int ble_gap_disc(uint8_t own, int32_t ms, const struct ble_gap_disc_params *params, ble_gap_event_fn *cb, void *arg);
int ble_gap_disc_active(void);
int ble_gap_disc_cancel(void);
int ble_hs_adv_parse_fields(struct ble_hs_adv_fields *out, const uint8_t *data, uint8_t length);

/* the KVM's questions */
struct ble_gatt_error { uint16_t status; };
struct ble_gatt_svc { uint16_t start_handle, end_handle; };
struct ble_gatt_chr { uint16_t val_handle; ble_uuid128_t uuid; };
struct ble_gatt_dsc { uint16_t handle; ble_uuid128_t uuid; };
struct ble_gatt_attr { uint16_t handle; struct os_mbuf *om; };
typedef int ble_gatt_disc_svc_fn(uint16_t, const struct ble_gatt_error *, const struct ble_gatt_svc *, void *);
typedef int ble_gatt_chr_fn(uint16_t, const struct ble_gatt_error *, const struct ble_gatt_chr *, void *);
typedef int ble_gatt_dsc_fn(uint16_t, const struct ble_gatt_error *, uint16_t, const struct ble_gatt_dsc *, void *);
typedef int ble_gatt_attr_fn(uint16_t, const struct ble_gatt_error *, struct ble_gatt_attr *, void *);
int ble_gattc_disc_svc_by_uuid(uint16_t conn, const ble_uuid_t *uuid, ble_gatt_disc_svc_fn *cb, void *arg);
int ble_gattc_disc_all_chrs(uint16_t conn, uint16_t first, uint16_t last, ble_gatt_chr_fn *cb, void *arg);
int ble_gattc_disc_all_dscs(uint16_t conn, uint16_t first, uint16_t last, ble_gatt_dsc_fn *cb, void *arg);
int ble_gattc_write_flat(uint16_t conn, uint16_t handle, const void *data, uint16_t length, ble_gatt_attr_fn *cb, void *arg);
int ble_gattc_read(uint16_t conn, uint16_t handle, ble_gatt_attr_fn *cb, void *arg);
