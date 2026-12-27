#include "pb_board.h"

#include <string.h>

#include "driver/gpio.h"
#include "esp_check.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "host/ble_hs.h"
#include "host/util/util.h"
#include "nimble/nimble_port.h"
#include "nimble/nimble_port_freertos.h"
#include "nvs.h"
#include "pb_proto.h"
#include "services/gap/ble_svc_gap.h"
#include "services/gatt/ble_svc_gatt.h"

static const char *TAG = "pb_board";

#define HOLD_MIN_MS 100U
#define HOLD_MAX_MS 12000U
#define GUARD_MS 300U          /* the second timer opens the relay this much later */
#define GAP_MS 2000            /* pause after a press */
#define WINDOW_MS 120000       /* time to pick the board on the KVM */
#define LINKS CONFIG_BT_NIMBLE_MAX_CONNECTIONS /* a stranger on one leaves the others free */
#define LINK_MAX_MS 20000      /* nobody may keep a connection for longer */
#define LINK_EARLY_MS 5000     /* a question may come this long before NimBLE reports the connection */
#define LINK_STUCK_MS 60000    /* even a peer that has gone silent is off by then */
#define CARE_MS 5000           /* how often the board looks after itself */
#define CARE_LOST_MS 40000     /* not well for this long: restart */
#define LOCK_MS 1000           /* in timers: the guard waits behind them */
#ifndef FRESH_START_MS
#define FRESH_START_MS (24 * 3600 * 1000LL)
#endif

typedef struct {
    uint64_t last_id;
    uint8_t state;
} pb_saved_t;

typedef struct {
    uint16_t conn; /* BLE_HS_CONN_HANDLE_NONE: free */
    int64_t since_ms;
    uint64_t nonce; /* for one press on this link: a recorded command is worth nothing later */
    /* A new key waits here until its sender has proved it with a signed check. */
    bool has_new_key;
    uint8_t new_key[PB_KEY_LEN];
} link_t;

static pb_board_config_t s_config;
static SemaphoreHandle_t s_lock;
static TaskHandle_t s_press_task;
static esp_timer_handle_t s_guard;
static pb_status_t s_status;
static uint16_t s_hold_ms;
static int64_t s_released_at_ms = -1000000;
static uint8_t s_own_addr_type;
static uint8_t s_key[PB_KEY_LEN];
static bool s_has_key;
static link_t s_links[LINKS];
static bool s_window_open;
static esp_timer_handle_t s_window_timer;
static esp_timer_handle_t s_care_lost;

static int64_t now_ms(void) { return esp_timer_get_time() / 1000; }

/* The clock of some ESP32-C6 may jump back (ESP-IDF issue 19036): that counts as long ago. */
static int64_t ms_since(int64_t then)
{
    const int64_t since = now_ms() - then;
    return since >= 0 ? since : INT64_MAX;
}

static uint64_t new_nonce(void) { return ((uint64_t)esp_random() << 32) | esp_random(); }

/* Call with the lock held. BLE_HS_CONN_HANDLE_NONE finds a free place. */
static link_t *link_of(uint16_t conn)
{
    for (int i = 0; i < LINKS; ++i) if (s_links[i].conn == conn) return &s_links[i];
    return NULL;
}

/* Call with the lock held. A KVM may ask before NimBLE has told us about its
 * connection, so the first of the two gives it a place and a random number. */
static link_t *link_for(uint16_t conn)
{
    link_t *link = link_of(conn);
    if (link == NULL && (link = link_of(BLE_HS_CONN_HANDLE_NONE)) != NULL) {
        *link = (link_t){ .conn = conn, .since_ms = now_ms(), .nonce = new_nonce() };
    }
    return link;
}

static void relay_set(bool on)
{
    gpio_set_level(s_config.relay_gpio, on ? 1 : 0);
    if (s_config.on_relay != NULL) s_config.on_relay(on);
}

/* A pin of a chip that is starting floats, and the relay could twitch. */
static void restart(const char *why)
{
    relay_set(false);
    (void)gpio_hold_en(s_config.relay_gpio);
    ESP_LOGW(TAG, "restarting: %s", why);
    esp_restart();
}

static void guard_fired(void *arg)
{
    (void)arg;
    restart("the guard timer opened the relay");
}

static esp_err_t save(void)
{
    const pb_saved_t saved = { .last_id = s_status.last_id, .state = s_status.state };
    nvs_handle_t nvs;
    ESP_RETURN_ON_ERROR(nvs_open("pb", NVS_READWRITE, &nvs), TAG, "nvs open");
    esp_err_t error = nvs_set_blob(nvs, "last", &saved, sizeof(saved));
    if (error == ESP_OK) error = nvs_commit(nvs);
    nvs_close(nvs);
    return error;
}

static void load(void)
{
    pb_saved_t saved = { 0 };
    size_t size = sizeof(saved);
    nvs_handle_t nvs;
    if (nvs_open("pb", NVS_READONLY, &nvs) != ESP_OK) return;
    if (nvs_get_blob(nvs, "last", &saved, &size) == ESP_OK && size == sizeof(saved)) {
        s_status.last_id = saved.last_id;
        s_status.state = saved.state == PB_STATE_PRESSING ? PB_STATE_INTERRUPTED : saved.state;
    }
    size = sizeof(s_key);
    s_has_key = nvs_get_blob(nvs, "key", s_key, &size) == ESP_OK && size == sizeof(s_key);
    nvs_close(nvs);
}

/* Call with the lock held. */
static void close_window(void)
{
    s_window_open = false;
    for (int i = 0; i < LINKS; ++i) s_links[i].has_new_key = false;
    (void)esp_timer_stop(s_window_timer);
}

/* Call with the lock held. */
static esp_err_t take_new_key(link_t *link)
{
    nvs_handle_t nvs;
    ESP_RETURN_ON_ERROR(nvs_open("pb", NVS_READWRITE, &nvs), TAG, "nvs open");
    esp_err_t error = nvs_set_blob(nvs, "key", link->new_key, sizeof(link->new_key));
    if (error == ESP_OK) error = nvs_commit(nvs);
    nvs_close(nvs);
    if (error != ESP_OK) return error;
    memcpy(s_key, link->new_key, sizeof(s_key));
    s_has_key = true;
    close_window();
    return ESP_OK;
}

/* Call with the lock held. The id is on flash before the relay closes, so a
 * power cut can lose a press but can never repeat one. */
static int press_locked(uint64_t id, uint16_t hold_ms)
{
    if (s_status.state == PB_STATE_PRESSING || ms_since(s_released_at_ms) < GAP_MS) return PB_ATT_ERR_BUSY;
    const pb_status_t before = s_status;
    s_status.last_id = id;
    s_status.state = PB_STATE_PRESSING;
    if (save() != ESP_OK) {
        s_status = before;
        return PB_ATT_ERR_BUSY;
    }
    s_status.presses++;
    s_hold_ms = hold_ms;
    xTaskNotifyGive(s_press_task);
    return 0;
}

static void window_expired(void *arg);
static void care_lost(void *arg);

static void press_task(void *arg)
{
    (void)arg;
    for (;;) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        /* Without the guard the relay stays open. */
        const bool guarded = esp_timer_start_once(s_guard, (uint64_t)(s_hold_ms + GUARD_MS) * 1000U) == ESP_OK;
        if (guarded) {
            relay_set(true);
            s_status.relay_on = true;
            vTaskDelay(pdMS_TO_TICKS(s_hold_ms));
            relay_set(false);
            (void)esp_timer_stop(s_guard);
        }

        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_status.relay_on = false;
        s_status.state = guarded ? PB_STATE_DONE : PB_STATE_INTERRUPTED;
        s_released_at_ms = now_ms();
        (void)save();
        xSemaphoreGive(s_lock);
        ESP_LOGI(TAG, "press over, memory=%u stack=%u", (unsigned)esp_get_free_heap_size(),
                 (unsigned)uxTaskGetStackHighWaterMark(NULL));
    }
}

void pb_board_relay_off(int relay_gpio)
{
    (void)gpio_set_level(relay_gpio, 0);
    (void)gpio_set_direction(relay_gpio, GPIO_MODE_OUTPUT);
    (void)gpio_hold_dis(relay_gpio);
}

esp_err_t pb_board_init(const pb_board_config_t *config)
{
    s_config = *config;
    pb_board_relay_off(config->relay_gpio);
    const gpio_config_t pin = {
        .pin_bit_mask = 1ULL << config->relay_gpio,
        .mode = GPIO_MODE_OUTPUT,
        .pull_down_en = GPIO_PULLDOWN_ENABLE,
    };
    ESP_RETURN_ON_ERROR(gpio_config(&pin), TAG, "relay pin");
    relay_set(false);

    s_lock = xSemaphoreCreateMutex();
    ESP_RETURN_ON_FALSE(s_lock != NULL, ESP_ERR_NO_MEM, TAG, "lock");
    for (int i = 0; i < LINKS; ++i) s_links[i].conn = BLE_HS_CONN_HANDLE_NONE;
    load();
    const esp_timer_create_args_t guard = { .callback = guard_fired, .name = "pb_guard" };
    ESP_RETURN_ON_ERROR(esp_timer_create(&guard, &s_guard), TAG, "guard");
    const esp_timer_create_args_t window = { .callback = window_expired, .name = "pb_window" };
    ESP_RETURN_ON_ERROR(esp_timer_create(&window, &s_window_timer), TAG, "window timer");
    const esp_timer_create_args_t care = { .callback = care_lost, .name = "pb_care" };
    ESP_RETURN_ON_ERROR(esp_timer_create(&care, &s_care_lost), TAG, "care timer");
    ESP_RETURN_ON_FALSE(xTaskCreate(press_task, "pb_press", 4096, NULL, 10, &s_press_task) == pdPASS,
                        ESP_ERR_NO_MEM, TAG, "press task");
    return ESP_OK;
}

/* ---- Bluetooth ---- */

static int set_adv_data(void);

static int on_command(uint16_t conn, uint16_t attr, struct ble_gatt_access_ctxt *ctxt, void *arg)
{
    (void)attr; (void)arg;
    uint8_t message[PB_MSG_LEN];
    uint16_t length = 0;
    pb_command_t command;
    bool paired = false;
    if (OS_MBUF_PKTLEN(ctxt->om) != PB_MSG_LEN ||
        ble_hs_mbuf_to_flat(ctxt->om, message, sizeof(message), &length) != 0) {
        return PB_ATT_ERR_BAD;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    int result;
    link_t *link = link_for(conn);
    if (link != NULL && link->has_new_key && s_window_open &&
        pb_command_decode(message, length, link->nonce, link->new_key, &command)) {
        /* The new key takes effect now, and not a moment earlier. */
        paired = command.op == PB_OP_CHECK && take_new_key(link) == ESP_OK;
        result = paired ? 0 : PB_ATT_ERR_BUSY;
    } else if (link == NULL) {
        result = PB_ATT_ERR_BUSY; /* no place free: not a wrong key, the KVM may connect again */
    } else if (!s_has_key || !pb_command_decode(message, length, link->nonce, s_key, &command)) {
        result = PB_ATT_ERR_AUTH;
    } else if (command.op == PB_OP_CHECK) {
        result = 0;
        paired = s_window_open; /* the same KVM again: it keeps its key */
        close_window();
    } else if (command.op != PB_OP_SHORT && command.op != PB_OP_LONG) {
        result = PB_ATT_ERR_BAD;
    } else if (command.id == s_status.last_id) {
        result = 0; /* a repeat: answer yes, do not press */
    } else if (command.hold_ms < HOLD_MIN_MS || command.hold_ms > HOLD_MAX_MS) {
        result = PB_ATT_ERR_BAD;
    } else {
        result = press_locked(command.id, command.hold_ms);
        link->nonce = new_nonce(); /* also after "busy": the same message may not press later */
    }
    xSemaphoreGive(s_lock);
    if (paired) {
        ESP_LOGI(TAG, "a KVM is paired");
        if (ble_gap_adv_active()) (void)set_adv_data();
        if (s_config.on_window != NULL) s_config.on_window(PB_WINDOW_PAIRED);
    }
    return result;
}

/* NimBLE has already refused links that are not encrypted. */
static int on_key(uint16_t conn, uint16_t attr, struct ble_gatt_access_ctxt *ctxt, void *arg)
{
    (void)attr; (void)arg;
    uint8_t key[PB_KEY_LEN];
    uint16_t length = 0;
    if (OS_MBUF_PKTLEN(ctxt->om) != PB_KEY_LEN ||
        ble_hs_mbuf_to_flat(ctxt->om, key, sizeof(key), &length) != 0) {
        return PB_ATT_ERR_BAD;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    link_t *link = link_for(conn);
    const bool open = link != NULL && s_window_open;
    if (open) {
        memcpy(link->new_key, key, sizeof(link->new_key));
        link->has_new_key = true;
    }
    xSemaphoreGive(s_lock);
    return open ? 0 : PB_ATT_ERR_CLOSED;
}

static int on_status(uint16_t conn, uint16_t attr, struct ble_gatt_access_ctxt *ctxt, void *arg)
{
    (void)attr; (void)arg;
    uint8_t message[PB_MSG_LEN];
    xSemaphoreTake(s_lock, portMAX_DELAY);
    pb_status_t status = s_status;
    const link_t *link = link_for(conn);
    if (link != NULL) status.nonce = link->nonce;
    pb_status_encode(&status, message);
    xSemaphoreGive(s_lock);
    return os_mbuf_append(ctxt->om, message, sizeof(message)) == 0 ? 0 : BLE_ATT_ERR_INSUFFICIENT_RES;
}

static const ble_uuid128_t s_uuid_service = PB_UUID_SERVICE;
static const ble_uuid128_t s_uuid_command = PB_UUID_COMMAND;
static const ble_uuid128_t s_uuid_status = PB_UUID_STATUS;
static const ble_uuid128_t s_uuid_key = PB_UUID_KEY;

static const struct ble_gatt_svc_def s_services[] = {
    {
        .type = BLE_GATT_SVC_TYPE_PRIMARY,
        .uuid = &s_uuid_service.u,
        .characteristics = (struct ble_gatt_chr_def[]) {
            { .uuid = &s_uuid_command.u, .access_cb = on_command, .flags = BLE_GATT_CHR_F_WRITE },
            { .uuid = &s_uuid_status.u, .access_cb = on_status, .flags = BLE_GATT_CHR_F_READ },
            { .uuid = &s_uuid_key.u, .access_cb = on_key,
              .flags = BLE_GATT_CHR_F_WRITE | BLE_GATT_CHR_F_WRITE_ENC, .min_key_size = 16 },
            { 0 },
        },
    },
    { 0 },
};

static int advertise(void);

static int on_gap(struct ble_gap_event *event, void *arg)
{
    (void)arg;
    bool known = false;
    link_t *link;
    switch (event->type) {
    case BLE_GAP_EVENT_CONNECT:
        xSemaphoreTake(s_lock, portMAX_DELAY);
        link = link_of(event->connect.conn_handle);
        /* It failed or is over already, or the end of an older one was never reported. */
        if (link != NULL && (event->connect.status != 0 || ms_since(link->since_ms) > LINK_EARLY_MS)) {
            link->conn = BLE_HS_CONN_HANDLE_NONE;
        }
        known = event->connect.status == 0 && link_for(event->connect.conn_handle) != NULL;
        xSemaphoreGive(s_lock);
        /* NimBLE also says "failed" about a link that is up, when the other
         * side refused a question. It would stay for ever. */
        if (!known) (void)ble_gap_terminate(event->connect.conn_handle, BLE_ERR_REM_USER_CONN_TERM);
        break;
    case BLE_GAP_EVENT_DISCONNECT:
        xSemaphoreTake(s_lock, portMAX_DELAY);
        link = link_of(event->disconnect.conn.conn_handle);
        if (link != NULL) *link = (link_t){ .conn = BLE_HS_CONN_HANDLE_NONE };
        xSemaphoreGive(s_lock);
        break;
    case BLE_GAP_EVENT_ADV_COMPLETE:
        break;
    default:
        return 0;
    }
    (void)advertise();
    return 0;
}

static int set_adv_data(void)
{
    static uint8_t data[PB_ADV_LEN]; /* NimBLE keeps the pointer */
    xSemaphoreTake(s_lock, portMAX_DELAY);
    pb_adv_encode((s_window_open ? PB_ADV_OPEN : 0) | (s_has_key ? PB_ADV_PAIRED : 0), data);
    xSemaphoreGive(s_lock);
    const struct ble_hs_adv_fields fields = {
        .flags = BLE_HS_ADV_F_DISC_GEN | BLE_HS_ADV_F_BREDR_UNSUP,
        .uuids128 = &s_uuid_service, .num_uuids128 = 1, .uuids128_is_complete = 1,
        .mfg_data = data, .mfg_data_len = sizeof(data),
    };
    return ble_gap_adv_set_fields(&fields);
}

/* Also while somebody is connected, as long as a place is free. */
static int advertise(void)
{
    struct ble_gap_adv_params params = {
        .conn_mode = BLE_GAP_CONN_MODE_UND,
        .disc_mode = BLE_GAP_DISC_MODE_GEN,
        .itvl_min = BLE_GAP_ADV_ITVL_MS(100),
        .itvl_max = BLE_GAP_ADV_ITVL_MS(120),
    };
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const bool full = link_of(BLE_HS_CONN_HANDLE_NONE) == NULL;
    xSemaphoreGive(s_lock);
    if (full || ble_gap_adv_active()) return 0;
    int rc = set_adv_data();
    if (rc == 0) {
        rc = ble_gap_adv_start(s_own_addr_type, NULL, BLE_HS_FOREVER, &params, on_gap, NULL);
    }
    if (rc == BLE_HS_EALREADY) rc = 0;
    if (rc != 0) ESP_LOGE(TAG, "advertising failed: %d", rc);
    return rc;
}

/* Nothing here may wait for the radio chip: care_lost() needs the same task.
 * The next look the board takes at itself tells the KVMs. */
static void window_expired(void *arg)
{
    (void)arg;
    if (xSemaphoreTake(s_lock, pdMS_TO_TICKS(LOCK_MS)) != pdTRUE) {
        (void)esp_timer_start_once(s_window_timer, LOCK_MS * 1000ULL);
        return;
    }
    /* Somebody held the button again in this very moment: the new window goes on. */
    const bool again = esp_timer_is_active(s_window_timer);
    if (!again) close_window();
    xSemaphoreGive(s_lock);
    if (!again && s_config.on_window != NULL) s_config.on_window(PB_WINDOW_CLOSED);
}

void pb_board_open_window(void)
{
    (void)esp_timer_stop(s_window_timer);
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_window_open = esp_timer_start_once(s_window_timer, WINDOW_MS * 1000ULL) == ESP_OK;
    const bool open = s_window_open;
    xSemaphoreGive(s_lock);
    if (ble_gap_adv_active()) (void)set_adv_data();
    ESP_LOGI(TAG, "waiting for a KVM: %d", open);
    if (open && s_config.on_window != NULL) s_config.on_window(PB_WINDOW_OPEN);
}

/* ---- Nobody is there to pull the plug, so the board looks after itself ---- */

/* False when a connection does not go away: its end was never reported. */
static bool close_old_links(void)
{
    uint16_t old[LINKS];
    int count = 0;
    bool stuck = false;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    for (int i = 0; i < LINKS; ++i) {
        const int64_t age = ms_since(s_links[i].since_ms);
        if (s_links[i].conn == BLE_HS_CONN_HANDLE_NONE || age < LINK_MAX_MS) continue;
        old[count++] = s_links[i].conn;
        if (age >= LINK_STUCK_MS) stuck = true;
    }
    xSemaphoreGive(s_lock);
    for (int i = 0; i < count; ++i) {
        ESP_LOGW(TAG, "closing a connection that lasted too long");
        (void)ble_gap_terminate(old[i], BLE_ERR_REM_USER_CONN_TERM);
    }
    return !stuck;
}

/* NimBLE's own task has to pass this on. The radio chip's answers do not go
 * through it, so nothing else here would notice that it hangs. */
static struct ble_npl_event s_ping;
static volatile bool s_ping_back = true;
static void on_ping(struct ble_npl_event *event) { (void)event; s_ping_back = true; }

static bool host_alive(void)
{
    const bool alive = s_ping_back;
    s_ping_back = false;
    ble_npl_eventq_put(nimble_port_get_dflt_eventq(), &s_ping);
    return alive;
}

/* Off and on again instead of asking NimBLE whether the board is visible: it
 * may believe so while the radio chip has long stopped. */
static bool show_again(void)
{
    if (!ble_hs_synced()) return false; /* asking now could wait for ever */
    const int rc = ble_gap_adv_stop();
    return (rc == 0 || rc == BLE_HS_EALREADY) && advertise() == 0;
}

/* Some faults of the radio chip do not show from inside: it says yes to
 * everything and sends nothing. So the board starts afresh once a day. */
static void start_afresh(void)
{
    if (now_ms() < FRESH_START_MS) return;
    xSemaphoreTake(s_lock, portMAX_DELAY); /* no press can start any more */
    bool idle = s_status.state != PB_STATE_PRESSING && !s_window_open;
    for (int i = 0; i < LINKS; ++i) if (s_links[i].conn != BLE_HS_CONN_HANDLE_NONE) idle = false;
    if (idle) {
        restart("a fresh start, as every day");
    }
    xSemaphoreGive(s_lock);
}

/* Every step in here may wait for the radio chip, even for ever. So the timer
 * decides: it restarts the board unless a round went well in time. */
static void care_task(void *arg)
{
    (void)arg;
    for (bool well = true;;) {
        if (well) {
            (void)esp_timer_stop(s_care_lost);
            (void)esp_timer_start_once(s_care_lost, CARE_LOST_MS * 1000ULL);
        }
        vTaskDelay(pdMS_TO_TICKS(CARE_MS));
        start_afresh();
        well = close_old_links();
        if (!host_alive()) well = false;
        if (!show_again()) well = false;
    }
}

static void care_lost(void *arg)
{
    (void)arg;
    /* With the lock no press can start any more. Whoever keeps it for a second is stuck. */
    if (xSemaphoreTake(s_lock, pdMS_TO_TICKS(LOCK_MS)) == pdTRUE && s_status.state == PB_STATE_PRESSING) {
        (void)esp_timer_start_once(s_care_lost, 2 * HOLD_MAX_MS * 1000ULL);
        xSemaphoreGive(s_lock);
        return;
    }
    restart("Bluetooth does not come back");
}

static void on_sync(void)
{
    if (ble_hs_util_ensure_addr(0) != 0 || ble_hs_id_infer_auto(0, &s_own_addr_type) != 0) {
        ESP_LOGE(TAG, "no Bluetooth address");
        return;
    }
    (void)advertise();
    ESP_LOGI(TAG, "Bluetooth ready");
}

static void host_task(void *arg)
{
    (void)arg;
    nimble_port_run();
    nimble_port_freertos_deinit();
}

esp_err_t pb_board_start_ble(void)
{
    ESP_RETURN_ON_ERROR(nimble_port_init(), TAG, "nimble");
    ble_npl_event_init(&s_ping, on_ping, NULL);
    ble_hs_cfg.sync_cb = on_sync;
    /* Encrypted without a code to compare: the held button is the proof. The
     * build leaves out the old pairing that a listener could decrypt. */
    ble_hs_cfg.sm_io_cap = BLE_HS_IO_NO_INPUT_OUTPUT;
    ble_hs_cfg.sm_sc = 1;
    ble_hs_cfg.sm_bonding = 0;
    ble_hs_cfg.sm_mitm = 0;
    ble_svc_gap_init();
    ble_svc_gatt_init();
    ESP_RETURN_ON_FALSE(ble_gatts_count_cfg(s_services) == 0 && ble_gatts_add_svcs(s_services) == 0,
                        ESP_FAIL, TAG, "services");
    ESP_RETURN_ON_FALSE(ble_svc_gap_device_name_set("PC power button") == 0, ESP_FAIL, TAG, "name");
    nimble_port_freertos_init(host_task);
    ESP_RETURN_ON_FALSE(xTaskCreate(care_task, "pb_care", 4096, NULL, 4, NULL) == pdPASS,
                        ESP_ERR_NO_MEM, TAG, "care task");
    return ESP_OK;
}
