#include "pb_client.h"

#include <string.h>

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "host/ble_hs.h"
#include "host/util/util.h"
#include "nimble/nimble_port.h"
#include "nimble/nimble_port_freertos.h"

static const char *TAG = "pb_client";

#define CONNECT_MS 5000
#define STEP_MS 5000      /* one read, write or discovery; longer than the 4 s link timeout */
#define PAIRING_MS 12000  /* the key exchange for an encrypted link takes many packets */
#define SYNC_MS 5000
#define ROUND_MS 10000    /* a fresh start now and then, in case a search got stuck */
#define RETRY_PAUSE_MS 300
#define ERR_TIMEOUT (-100)
#define MEMORY_MIN 40000  /* of internal memory, in bytes */

/* Bluetooth listens half of the time, so Wi-Fi keeps the other half. */
static const struct ble_gap_conn_params CONNECTION = {
    .scan_itvl = 160,          /* 100 ms */
    .scan_window = 80,         /* 50 ms */
    .itvl_min = 24,            /* 30 ms */
    .itvl_max = 36,            /* 45 ms */
    .latency = 0,
    .supervision_timeout = 400, /* 4 s, survives a Wi-Fi channel scan */
    .min_ce_len = 0,
    .max_ce_len = 0,
};

static SemaphoreHandle_t s_step;    /* one pending step finished */
static SemaphoreHandle_t s_synced;
static SemaphoreHandle_t s_notified;
static SemaphoreHandle_t s_closed;
static SemaphoreHandle_t s_host_done;
static volatile uint32_t s_sequence; /* drops answers to steps that timed out */
static volatile int s_step_error;
static volatile uint16_t s_connection = BLE_HS_CONN_HANDLE_NONE;
static uint8_t s_own_addr_type;
static uint8_t s_data[24];
static volatile uint16_t s_data_length;
static uint8_t s_answer[24]; /* the finger's */
static volatile uint16_t s_answer_length;
static volatile bool s_answer_awaited;
static volatile bool s_host_ran;
static uint16_t s_first, s_last;
static uint16_t s_write_handle, s_read_handle, s_cccd_handle, s_key_handle;
static void *s_encryption_step;
static const ble_uuid_t *s_write_uuid, *s_read_uuid;

static const ble_uuid128_t RELAY_SERVICE = PB_UUID_SERVICE;
static const ble_uuid128_t RELAY_COMMAND = PB_UUID_COMMAND;
static const ble_uuid128_t RELAY_STATUS = PB_UUID_STATUS;
static const ble_uuid128_t RELAY_KEY = PB_UUID_KEY;

static int64_t now_ms(void) { return esp_timer_get_time() / 1000; }

static void *begin(void)
{
    s_sequence++;
    s_step_error = 0;
    s_data_length = 0;
    (void)xSemaphoreTake(s_step, 0);
    return (void *)(uintptr_t)s_sequence;
}

static bool current(void *arg) { return (uint32_t)(uintptr_t)arg == s_sequence; }

static void finish(int error)
{
    s_step_error = error;
    xSemaphoreGive(s_step);
}

static int wait_step(int started, uint32_t timeout_ms)
{
    if (started != 0) return started;
    if (xSemaphoreTake(s_step, pdMS_TO_TICKS(timeout_ms)) != pdTRUE) {
        s_sequence++;
        return ERR_TIMEOUT;
    }
    return s_step_error;
}

static int on_gap(struct ble_gap_event *event, void *arg)
{
    switch (event->type) {
    case BLE_GAP_EVENT_CONNECT:
        if (event->connect.status == 0) s_connection = event->connect.conn_handle;
        if (current(arg)) {
            finish(event->connect.status);
        } else if (event->connect.status == 0) {
            (void)ble_gap_terminate(event->connect.conn_handle, BLE_ERR_REM_USER_CONN_TERM);
        }
        break;
    case BLE_GAP_EVENT_ENC_CHANGE:
        if (s_encryption_step != NULL && current(s_encryption_step)) {
            s_encryption_step = NULL;
            finish(event->enc_change.status);
        }
        break;
    case BLE_GAP_EVENT_DISCONNECT:
        s_connection = BLE_HS_CONN_HANDLE_NONE;
        if (current(arg)) finish(event->disconnect.reason); /* lost before NimBLE called it connected */
        xSemaphoreGive(s_closed);
        break;
    case BLE_GAP_EVENT_NOTIFY_RX: {
        uint16_t length = 0;
        if (s_answer_awaited && event->notify_rx.conn_handle == s_connection &&
            event->notify_rx.attr_handle == s_read_handle &&
            ble_hs_mbuf_to_flat(event->notify_rx.om, s_answer, sizeof(s_answer), &length) == 0) {
            s_answer_awaited = false;
            s_answer_length = length;
            xSemaphoreGive(s_notified);
        }
        break;
    }
    default:
        break;
    }
    return 0;
}

static int on_service(uint16_t conn, const struct ble_gatt_error *error,
                      const struct ble_gatt_svc *service, void *arg)
{
    (void)conn;
    if (!current(arg)) return BLE_HS_EDONE;
    if (error->status == 0) {
        s_first = service->start_handle;
        s_last = service->end_handle;
    } else {
        finish(error->status != BLE_HS_EDONE ? error->status : s_first != 0 ? 0 : BLE_HS_ENOENT);
    }
    return 0;
}

static int on_characteristic(uint16_t conn, const struct ble_gatt_error *error,
                             const struct ble_gatt_chr *characteristic, void *arg)
{
    (void)conn;
    if (!current(arg)) return BLE_HS_EDONE;
    if (error->status == 0) {
        if (ble_uuid_cmp(&characteristic->uuid.u, s_write_uuid) == 0) s_write_handle = characteristic->val_handle;
        if (ble_uuid_cmp(&characteristic->uuid.u, s_read_uuid) == 0) s_read_handle = characteristic->val_handle;
        if (ble_uuid_cmp(&characteristic->uuid.u, &RELAY_KEY.u) == 0) s_key_handle = characteristic->val_handle;
    } else {
        finish(error->status != BLE_HS_EDONE ? error->status :
               s_write_handle != 0 && s_read_handle != 0 ? 0 : BLE_HS_ENOENT);
    }
    return 0;
}

static int on_descriptor(uint16_t conn, const struct ble_gatt_error *error, uint16_t chr,
                         const struct ble_gatt_dsc *descriptor, void *arg)
{
    (void)conn; (void)chr;
    if (!current(arg)) return BLE_HS_EDONE;
    if (error->status == 0) {
        if (ble_uuid_u16(&descriptor->uuid.u) == BLE_GATT_DSC_CLT_CFG_UUID16 && s_cccd_handle == 0) {
            s_cccd_handle = descriptor->handle;
        }
    } else {
        finish(error->status != BLE_HS_EDONE ? error->status : s_cccd_handle != 0 ? 0 : BLE_HS_ENOENT);
    }
    return 0;
}

static int on_attribute(uint16_t conn, const struct ble_gatt_error *error,
                        struct ble_gatt_attr *attribute, void *arg)
{
    (void)conn;
    if (!current(arg)) return 0;
    if (error->status == 0 && attribute != NULL && attribute->om != NULL) {
        uint16_t length = 0;
        if (ble_hs_mbuf_to_flat(attribute->om, s_data, sizeof(s_data), &length) == 0) s_data_length = length;
    }
    finish(error->status);
    return 0;
}

static int discover(const ble_uuid_t *service, const ble_uuid_t *write_uuid, const ble_uuid_t *read_uuid)
{
    s_first = s_last = s_write_handle = s_read_handle = s_cccd_handle = s_key_handle = 0;
    s_write_uuid = write_uuid;
    s_read_uuid = read_uuid;
    void *step = begin();
    int rc = wait_step(ble_gattc_disc_svc_by_uuid(s_connection, service, on_service, step), STEP_MS);
    if (rc != 0) return rc;
    step = begin();
    return wait_step(ble_gattc_disc_all_chrs(s_connection, s_first, s_last, on_characteristic, step), STEP_MS);
}

static int write_value(uint16_t handle, const void *data, uint16_t length)
{
    void *step = begin();
    return wait_step(ble_gattc_write_flat(s_connection, handle, data, length, on_attribute, step), STEP_MS);
}

static int read_value(uint16_t handle)
{
    void *step = begin();
    return wait_step(ble_gattc_read(s_connection, handle, on_attribute, step), STEP_MS);
}

/* False when the link did not go away in time. */
static bool close_link(void)
{
    (void)xSemaphoreTake(s_closed, 0);
    uint16_t connection = s_connection;
    if (connection == BLE_HS_CONN_HANDLE_NONE) return true;
    if (ble_gap_terminate(connection, BLE_ERR_REM_USER_CONN_TERM) != 0) {
        return s_connection == BLE_HS_CONN_HANDLE_NONE;
    }
    return xSemaphoreTake(s_closed, pdMS_TO_TICKS(6000)) == pdTRUE;
}

static int open_link(const pb_target_t *target)
{
    ble_addr_t peer = { .type = target->address_type };
    for (int i = 0; i < 6; ++i) peer.val[i] = target->address[5 - i];
    (void)xSemaphoreTake(s_closed, 0);
    void *step = begin();
    int rc = wait_step(ble_gap_connect(s_own_addr_type, &peer, CONNECT_MS, &CONNECTION, on_gap, step),
                       CONNECT_MS + 1000);
    if (rc == ERR_TIMEOUT) {
        /* NimBLE may be repeating a failed connect by itself: call it off. */
        (void)ble_gap_conn_cancel();
        for (int i = 0; i < 20 && ble_gap_conn_active(); ++i) vTaskDelay(pdMS_TO_TICKS(50));
        if (!ble_gap_conn_active()) rc = BLE_HS_ETIMEOUT;
    }
    return rc;
}

/* ---- Relay board: repeating is safe, the board knows the id ---- */

typedef enum { STEP_AGAIN, STEP_FINAL } outcome_t;

typedef struct {
    const pb_target_t *target;
    const pb_command_t *command; /* NULL while pairing */
    int64_t deadline;
    bool maybe_sent;
} job_t;

static outcome_t press_relay(job_t *job, pb_report_t *report)
{
    const pb_target_t *target = job->target;
    const pb_command_t *command = job->command;
    int rc = discover(&RELAY_SERVICE.u, &RELAY_COMMAND.u, &RELAY_STATUS.u);
    while (rc == 0 && now_ms() < job->deadline) {
        pb_status_t status;
        rc = read_value(s_read_handle);
        if (rc != 0) break;
        if (!pb_status_decode(s_data, s_data_length, &status)) {
            rc = BLE_HS_EBADDATA;
            break;
        }
        if (status.last_id == command->id) {
            job->maybe_sent = true;
            if (status.state == PB_STATE_DONE) {
                report->result = PB_RESULT_DONE;
                return STEP_FINAL;
            }
            if (status.state == PB_STATE_INTERRUPTED) {
                report->result = PB_RESULT_UNKNOWN;
                return STEP_FINAL;
            }
            vTaskDelay(pdMS_TO_TICKS(250));
            continue;
        }
        job->maybe_sent = false; /* the board says it never got this id */
        if (status.state == PB_STATE_PRESSING) {
            vTaskDelay(pdMS_TO_TICKS(500));
            continue;
        }
        uint8_t message[PB_MSG_LEN];
        if (!pb_command_encode(command, status.nonce, target->key, message)) return STEP_AGAIN;
        job->maybe_sent = true;
        rc = write_value(s_write_handle, message, sizeof(message));
        if (rc == BLE_HS_ERR_ATT_BASE + PB_ATT_ERR_BUSY) {
            job->maybe_sent = false;
            vTaskDelay(pdMS_TO_TICKS(500));
            rc = 0;
        } else if (rc == BLE_HS_ERR_ATT_BASE + PB_ATT_ERR_AUTH || rc == BLE_HS_ERR_ATT_BASE + PB_ATT_ERR_BAD) {
            job->maybe_sent = false;
            report->result = PB_RESULT_REFUSED;
            report->last_error = rc;
            return STEP_FINAL;
        }
    }
    report->last_error = rc;
    return STEP_AGAIN;
}

/* Proves our key without pressing. */
static int check_relay_key(const uint8_t key[PB_KEY_LEN])
{
    pb_status_t status;
    int rc = read_value(s_read_handle);
    if (rc != 0) return rc;
    if (!pb_status_decode(s_data, s_data_length, &status)) return BLE_HS_EBADDATA;
    const pb_command_t check = { .op = PB_OP_CHECK, .id = 1 };
    uint8_t message[PB_MSG_LEN];
    if (!pb_command_encode(&check, status.nonce, key, message)) return BLE_HS_EUNKNOWN;
    return write_value(s_write_handle, message, sizeof(message));
}

static int encrypt_link(void)
{
    s_encryption_step = begin();
    int rc = wait_step(ble_gap_security_initiate(s_connection), PAIRING_MS);
    s_encryption_step = NULL;
    return rc;
}

static outcome_t pair_relay(job_t *job, pb_report_t *report)
{
    const uint8_t *key = job->target->key;
    int rc = discover(&RELAY_SERVICE.u, &RELAY_COMMAND.u, &RELAY_STATUS.u);
    if (rc == 0 && s_key_handle == 0) rc = BLE_HS_ENOENT;
    /* The answer to an earlier try may have been lost: ask before writing. */
    if (rc == 0) rc = check_relay_key(key);
    if (rc == BLE_HS_ERR_ATT_BASE + PB_ATT_ERR_AUTH) {
        rc = encrypt_link();
        if (rc == 0) rc = write_value(s_key_handle, key, PB_KEY_LEN);
        if (rc == 0) rc = check_relay_key(key);
    }
    report->last_error = rc;
    if (rc == 0) {
        report->result = PB_RESULT_DONE;
        return STEP_FINAL;
    }
    if (rc == BLE_HS_ERR_ATT_BASE + PB_ATT_ERR_CLOSED) {
        report->result = PB_RESULT_REFUSED;
        return STEP_FINAL;
    }
    return STEP_AGAIN;
}

/* ---- SwitchBot Bot: it has no id, so an unanswered press is never repeated ---- */

static const ble_uuid128_t BOT_SERVICE = BLE_UUID128_INIT(
    0x1b, 0xc5, 0xd5, 0xa5, 0x02, 0x00, 0xb8, 0x9f, 0xe6, 0x11, 0x4d, 0x22, 0x00, 0x0d, 0xa2, 0xcb);
static const ble_uuid128_t BOT_WRITE = BLE_UUID128_INIT(
    0x1b, 0xc5, 0xd5, 0xa5, 0x02, 0x00, 0xb8, 0x9f, 0xe6, 0x11, 0x4d, 0x22, 0x02, 0x00, 0xa2, 0xcb);
static const ble_uuid128_t BOT_NOTIFY = BLE_UUID128_INIT(
    0x1b, 0xc5, 0xd5, 0xa5, 0x02, 0x00, 0xb8, 0x9f, 0xe6, 0x11, 0x4d, 0x22, 0x03, 0x00, 0xa2, 0xcb);

/* Leaves the reply in s_answer, its first byte in *answer. */
static int bot_ask(const uint8_t *request, uint16_t length, uint32_t answer_ms, uint8_t *answer)
{
    (void)xSemaphoreTake(s_notified, 0);
    s_answer_awaited = true;
    int rc = write_value(s_write_handle, request, length);
    if (rc == 0 && xSemaphoreTake(s_notified, pdMS_TO_TICKS(answer_ms)) != pdTRUE) rc = ERR_TIMEOUT;
    s_answer_awaited = false;
    if (rc == 0 && s_answer_length == 0) rc = BLE_HS_EBADDATA;
    if (rc == 0) *answer = s_answer[0];
    return rc;
}

static int open_bot(void)
{
    int rc = discover(&BOT_SERVICE.u, &BOT_WRITE.u, &BOT_NOTIFY.u);
    if (rc == 0) {
        void *step = begin();
        rc = wait_step(ble_gattc_disc_all_dscs(s_connection, s_read_handle, s_last, on_descriptor, step), STEP_MS);
    }
    const uint8_t enable[2] = { 1, 0 };
    if (rc == 0) rc = write_value(s_cccd_handle, enable, sizeof(enable));
    return rc;
}

#define BOT_OK 0x01
#define BOT_BUSY 0x03 /* it did not move */
#define BOT_ANSWER_MS 3000
#define BOT_STATE_LENGTH 11 /* at least; its other answers are shorter */

typedef struct {
    bool press_mode;
    uint8_t hold_s;
} bot_state_t;

/* Asks for battery, mode and hold time; moves nothing. */
static int bot_state(uint8_t *answer, bot_state_t *state, pb_report_t *report)
{
    const uint8_t ask[2] = { 0x57, 0x02 };
    int rc = bot_ask(ask, sizeof(ask), BOT_ANSWER_MS, answer);
    if (rc != 0 || *answer != BOT_OK) return rc;
    if (s_answer_length < BOT_STATE_LENGTH) return BLE_HS_EBADDATA;
    report->battery = (int8_t)(s_answer[1] & 0x7F);
    state->press_mode = (s_answer[9] & 0xF0) == 0;
    state->hold_s = s_answer[10];
    return 0;
}

static int bot_set_hold(uint8_t hold_s, uint8_t *answer)
{
    const uint8_t set_hold[4] = { 0x57, 0x0F, 0x08, hold_s };
    return bot_ask(set_hold, sizeof(set_hold), BOT_ANSWER_MS, answer);
}

/* True when the job is over because the finger said no to a question. */
static bool bot_refused(int rc, uint8_t answer, pb_report_t *report)
{
    if (rc != 0 || answer == BOT_OK || answer == BOT_BUSY) return false;
    report->result = PB_RESULT_REFUSED;
    report->last_error = answer;
    return true;
}

/* The finger may say yes before its arm is done, and nobody knows whether it
 * goes on holding without a link. So the link stays until the time is over. */
static pb_result_t bot_pressed(uint8_t hold_s)
{
    if (hold_s == 0) return PB_RESULT_DONE;
    if (xSemaphoreTake(s_closed, pdMS_TO_TICKS(hold_s * 1000U + 1000U)) == pdTRUE) return PB_RESULT_UNKNOWN;
    /* Somebody may use the finger's own app next: leave it as it was. Its answer
     * also proves that the link was still there: one that broke in the last few
     * seconds has not been noticed yet. */
    uint8_t answer;
    return bot_set_hold(0, &answer) == 0 ? PB_RESULT_DONE : PB_RESULT_UNKNOWN;
}

static outcome_t press_bot(job_t *job, pb_report_t *report)
{
    const pb_command_t *command = job->command;
    const uint8_t hold_s = command->op == PB_OP_LONG ? (uint8_t)((command->hold_ms + 999U) / 1000U) : 0U;
    uint8_t answer = 0;
    bot_state_t state = { 0 };
    int rc = open_bot();
    if (rc == 0) rc = bot_state(&answer, &state, report);
    if (bot_refused(rc, answer, report)) return STEP_FINAL;
    if (rc == 0 && answer == BOT_OK) {
        if (!state.press_mode) {
            /* In switch mode a press answers "not supported" and moves the arm all the same. */
            report->result = PB_RESULT_REFUSED;
            report->last_error = PB_BOT_WRONG_MODE;
            return STEP_FINAL;
        }
        if (state.hold_s != hold_s) {
            /* A hold time left over from a forced shutdown would turn a normal
             * "on" into "on and off again". The next connection looks whether
             * the finger took the new one, and presses. So nothing it still says
             * about this can pass for its answer to the press. */
            rc = bot_set_hold(hold_s, &answer);
            if (bot_refused(rc, answer, report)) return STEP_FINAL;
            report->last_error = rc != 0 ? rc : BLE_HS_EBADDATA;
            return STEP_AGAIN;
        }
        /* It may tell its state twice. */
        vTaskDelay(pdMS_TO_TICKS(1000));
        const uint8_t press[3] = { 0x57, 0x01, 0x00 };
        rc = bot_ask(press, sizeof(press), BOT_ANSWER_MS + hold_s * 1000U, &answer);
        if (rc == 0 && s_answer_length >= BOT_STATE_LENGTH) rc = BLE_HS_EBADDATA; /* that was its state once more */
        report->last_error = rc != 0 ? rc : answer;
        if (rc != 0) {
            report->result = PB_RESULT_UNKNOWN;
            return STEP_FINAL;
        }
        switch (answer) {
        case BOT_OK:
            report->last_error = 0;
            report->result = bot_pressed(hold_s);
            return STEP_FINAL;
        case BOT_BUSY:
            break;
        case PB_BOT_LOW_BATTERY:
        case PB_BOT_PASSWORD:
            report->result = PB_RESULT_REFUSED;
            return STEP_FINAL;
        default: /* "error while executing" and the like: the arm may have moved */
            report->result = PB_RESULT_UNKNOWN;
            return STEP_FINAL;
        }
    }
    report->last_error = rc != 0 ? rc : answer;
    if (rc == 0) vTaskDelay(pdMS_TO_TICKS(1000)); /* busy: it needs a moment */
    return STEP_AGAIN;
}

static outcome_t pair_bot(job_t *job, pb_report_t *report)
{
    (void)job;
    uint8_t answer = 0;
    bot_state_t state = { 0 };
    int rc = open_bot();
    if (rc == 0) rc = bot_state(&answer, &state, report);
    if (bot_refused(rc, answer, report)) return STEP_FINAL;
    if (rc == BLE_HS_EBADDATA && answer == BOT_OK) {
        /* It answers, but does not tell its hold time: no other try changes that. */
        report->result = PB_RESULT_REFUSED;
        report->last_error = rc;
        return STEP_FINAL;
    }
    if (rc == 0 && answer == BOT_OK && !state.press_mode) {
        const uint8_t set_press_mode[4] = { 0x57, 0x03, 0x64, 0x00 };
        rc = bot_ask(set_press_mode, sizeof(set_press_mode), 5000, &answer);
        if (bot_refused(rc, answer, report)) return STEP_FINAL;
        return STEP_AGAIN; /* and look whether it took it */
    }
    report->last_error = rc != 0 ? rc : answer;
    if (rc != 0 || answer != BOT_OK) return STEP_AGAIN;
    report->last_error = 0;
    report->result = PB_RESULT_DONE;
    return STEP_FINAL;
}

/* ---- Bluetooth on, one job, Bluetooth off ---- */

static void on_sync(void)
{
    if (ble_hs_util_ensure_addr(0) == 0 && ble_hs_id_infer_auto(0, &s_own_addr_type) == 0) {
        xSemaphoreGive(s_synced);
    }
}

static void host_task(void *arg)
{
    (void)arg;
    s_host_ran = true;
    nimble_port_run();
    ESP_LOGI(TAG, "NimBLE's stack had %u bytes left", (unsigned)uxTaskGetStackHighWaterMark(NULL));
    xSemaphoreGive(s_host_done);
    nimble_port_freertos_deinit();
}

static bool make_semaphores(void)
{
    if (s_step == NULL) s_step = xSemaphoreCreateBinary();
    if (s_synced == NULL) s_synced = xSemaphoreCreateBinary();
    if (s_notified == NULL) s_notified = xSemaphoreCreateBinary();
    if (s_closed == NULL) s_closed = xSemaphoreCreateBinary();
    if (s_host_done == NULL) s_host_done = xSemaphoreCreateBinary();
    return s_step != NULL && s_synced != NULL && s_notified != NULL && s_closed != NULL && s_host_done != NULL;
}

static void bluetooth_off(const pb_radio_t *radio)
{
    /* NimBLE's task does not exist when the memory for it was missing. */
    if (s_host_ran) {
        while (nimble_port_stop() != 0) vTaskDelay(pdMS_TO_TICKS(100));
        /* That returns while the task may still look at what nimble_port_deinit()
         * frees: on two cores, wait until it has left. */
        (void)xSemaphoreTake(s_host_done, portMAX_DELAY);
    }
    (void)nimble_port_deinit();
    if (radio != NULL && radio->radio_off != NULL) radio->radio_off();
}

/* The Mini's Wi-Fi setup uses the same NimBLE and leaves its settings behind,
 * among them a key store that is freed by then. */
static void take_over_settings(void)
{
    ble_hs_cfg.sync_cb = on_sync;
    ble_hs_cfg.reset_cb = NULL;
    ble_hs_cfg.gatts_register_cb = NULL;
    ble_hs_cfg.store_read_cb = NULL;
    ble_hs_cfg.store_write_cb = NULL;
    ble_hs_cfg.store_delete_cb = NULL;
    ble_hs_cfg.store_status_cb = NULL;
    ble_hs_cfg.sm_io_cap = BLE_HS_IO_NO_INPUT_OUTPUT;
    ble_hs_cfg.sm_bonding = 0;
    ble_hs_cfg.sm_mitm = 0;
    ble_hs_cfg.sm_sc = 1;
    ble_hs_cfg.sm_our_key_dist = 0;
    ble_hs_cfg.sm_their_key_dist = 0;
}

static bool bluetooth_on(const pb_radio_t *radio)
{
    /* NimBLE asserts when it finds too little memory at its start, and the KVM
     * would restart. A press needs about this much, so nothing is lost. */
    if (heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT) < MEMORY_MIN) {
        ESP_LOGW(TAG, "too little memory for Bluetooth");
        return false;
    }
    if (radio != NULL && radio->radio_on != NULL && radio->radio_on() != ESP_OK) return false;
    if (nimble_port_init() != ESP_OK) {
        if (radio != NULL && radio->radio_off != NULL) radio->radio_off();
        return false;
    }
    (void)xSemaphoreTake(s_synced, 0);
    (void)xSemaphoreTake(s_host_done, 0);
    s_host_ran = false;
    s_connection = BLE_HS_CONN_HANDLE_NONE;
    take_over_settings();
    nimble_port_freertos_init(host_task);
    if (xSemaphoreTake(s_synced, pdMS_TO_TICKS(SYNC_MS)) == pdTRUE) return true;
    bluetooth_off(radio);
    return false;
}

static void run(job_t *job, const pb_radio_t *radio, uint32_t deadline_ms, pb_report_t *report)
{
    outcome_t (*const steps)(job_t *, pb_report_t *) =
        job->target->kind == PB_TARGET_RELAY ? (job->command != NULL ? press_relay : pair_relay) :
                                               (job->command != NULL ? press_bot : pair_bot);
    const int64_t start = now_ms();
    bool on = false;
    outcome_t outcome = STEP_AGAIN;
    job->deadline = start + deadline_ms;
    *report = (pb_report_t){ .result = PB_RESULT_NOT_PRESSED, .battery = -1 };
    if (!make_semaphores()) return;

    while (outcome == STEP_AGAIN && now_ms() < job->deadline) {
        if (!on) {
            report->radio_starts++;
            on = bluetooth_on(radio);
            if (!on) {
                /* Wi-Fi setup may hold Bluetooth, or the radio chip did not answer. */
                report->last_error = ERR_TIMEOUT;
                vTaskDelay(pdMS_TO_TICKS(1000));
                continue;
            }
        }
        report->connects++;
        bool stuck;
        int rc = open_link(job->target);
        if (rc == 0) {
            report->links++;
            outcome = steps(job, report);
            stuck = !close_link();
        } else {
            report->last_error = rc;
            /* No answer to a connect or to its cancel: nothing but a restart helps. */
            stuck = rc != BLE_HS_ETIMEOUT && rc != BLE_HS_HCI_ERR(BLE_ERR_CONN_ESTABLISHMENT);
        }
        if (outcome == STEP_FINAL) break;
        if (stuck) {
            ESP_LOGW(TAG, "restarting Bluetooth, last error %d", rc);
            bluetooth_off(radio);
            on = false;
        }
        vTaskDelay(pdMS_TO_TICKS(RETRY_PAUSE_MS));
    }
    if (outcome == STEP_AGAIN) report->result = job->maybe_sent ? PB_RESULT_UNKNOWN : PB_RESULT_NOT_PRESSED;
    if (on) bluetooth_off(radio);
    report->elapsed_ms = (uint32_t)(now_ms() - start);
}

void pb_client_press(const pb_target_t *target, const pb_command_t *command,
                     const pb_radio_t *radio, uint32_t deadline_ms, pb_report_t *report)
{
    job_t job = { .target = target, .command = command };
    run(&job, radio, deadline_ms, report);
}

void pb_client_pair(const pb_target_t *target, const pb_radio_t *radio,
                    uint32_t deadline_ms, pb_report_t *report)
{
    job_t job = { .target = target };
    run(&job, radio, deadline_ms, report);
}

/* ---- Search ---- */

static void (*s_on_found)(const pb_found_t *found);

/* "H" is the SwitchBot Bot. Its state is in the scan response. */
static bool is_bot(const struct ble_hs_adv_fields *fields, pb_found_t *found)
{
    const uint8_t *data = fields->svc_data_uuid16;
    if (data == NULL || fields->svc_data_uuid16_len < 5) return false;
    const uint16_t uuid = (uint16_t)(data[0] | (data[1] << 8));
    if ((uuid != 0xFD3D && uuid != 0x0D00) || (data[2] & 0x7F) != 'H') return false;
    found->kind = PB_TARGET_SWITCHBOT;
    found->battery = (int8_t)(data[4] & 0x7F);
    found->state = (data[2] & 0x80) != 0 ? PB_FOUND_PASSWORD :
                   (data[3] & 0x80) != 0 ? PB_FOUND_SWITCH_MODE : PB_FOUND_READY;
    return true;
}

static bool is_relay(const struct ble_hs_adv_fields *fields, pb_found_t *found)
{
    uint8_t flags;
    if (fields->num_uuids128 != 1 || ble_uuid_cmp(&fields->uuids128[0].u, &RELAY_SERVICE.u) != 0) return false;
    if (!pb_adv_decode(fields->mfg_data, fields->mfg_data_len, &flags)) return false;
    found->kind = PB_TARGET_RELAY;
    found->battery = -1;
    found->state = (flags & PB_ADV_OPEN) != 0 ? PB_FOUND_READY : PB_FOUND_HOLD_BUTTON;
    return true;
}

static int on_search(struct ble_gap_event *event, void *arg)
{
    if (event->type == BLE_GAP_EVENT_DISC_COMPLETE) {
        if (current(arg)) finish(0);
        return 0;
    }
    if (event->type != BLE_GAP_EVENT_DISC) return 0;
    struct ble_hs_adv_fields fields;
    pb_found_t found = { .rssi = event->disc.rssi, .address_type = event->disc.addr.type };
    if (ble_hs_adv_parse_fields(&fields, event->disc.data, event->disc.length_data) != 0) return 0;
    if (!is_relay(&fields, &found) && !is_bot(&fields, &found)) return 0;
    for (int i = 0; i < 6; ++i) found.address[i] = event->disc.addr.val[5 - i];
    s_on_found(&found);
    return 0;
}

bool pb_client_search(const pb_radio_t *radio, uint32_t duration_ms, const atomic_bool *stop,
                      void (*on_found)(const pb_found_t *found))
{
    const int64_t end = now_ms() + duration_ms;
    /* Listens all the time, as Espressif advises beside Wi-Fi: somebody is
     * waiting for the list, and Wi-Fi still takes its own turns. No duplicate
     * filter: it would hide a held button, and may hide the finger's answer. */
    const struct ble_gap_disc_params params = { .itvl = 160, .window = 160 };
    if (!make_semaphores() || !bluetooth_on(radio)) return false;
    s_on_found = on_found;
    while (now_ms() < end && !atomic_load(stop)) {
        void *step = begin();
        int rc = ble_gap_disc(s_own_addr_type, ROUND_MS, &params, on_search, step);
        bool over = false;
        for (int waited = 0; rc == 0 && !over && waited <= ROUND_MS + 1000 && !atomic_load(stop); waited += 100) {
            over = xSemaphoreTake(s_step, pdMS_TO_TICKS(100)) == pdTRUE;
        }
        if (ble_gap_disc_active()) (void)ble_gap_disc_cancel();
        if (over || atomic_load(stop)) continue;
        ESP_LOGW(TAG, "search got stuck: %d, restarting Bluetooth", rc);
        bluetooth_off(radio);
        if (!bluetooth_on(radio)) return false;
    }
    bluetooth_off(radio);
    return true;
}
