#include "jetkvm_power_button.h"

#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "jetkvm_c5_wifi.h"
#include "nvs.h"
#include "pb_client.h"
#include "psa/crypto.h"

static const char *TAG = "power_button";

#define DEADLINE_MS 40000U
#define SEARCH_MS 120000U /* as long as the relay board waits after its button was held */
#define SHORT_MS 500U
#define LONG_MS 11000U /* some mainboards want ten seconds */
#define JOB_MAX_MS 300000U /* the longest job takes three minutes: this one is stuck */
#define RESULT_KEPT_MS 600000U
#define FOUND_MAX 10
#define RECORD_VERSION 1
#define ID_LEN 18

typedef enum { PHASE_IDLE, PHASE_SEARCHING, PHASE_PAIRING, PHASE_PRESSING } phase_t;

typedef struct {
    uint8_t version;
    pb_target_t target;
} record_t;

static const pb_radio_t RADIO = { jetkvm_c5_wifi_bt_acquire, jetkvm_c5_wifi_bt_release };

static SemaphoreHandle_t s_lock; /* guards everything below */
static phase_t s_phase;
static pb_target_t s_target;
static bool s_configured;
static pb_target_t s_pending; /* the last board that was given a key, perhaps without an answer */
static bool s_has_pending;
static pb_target_t s_previous; /* the relay board that had the job before */
static bool s_has_previous;
static bool s_shown;
static bool s_available;
static pb_found_t s_found[FOUND_MAX];
static int s_found_count;
static pb_target_t s_choice;
static bool s_chosen;
static int s_battery = -1; /* the paired finger's, from the last contact */
static pb_command_t s_command;
static uint32_t s_presses;
static bool s_once; /* the caller of this press may send its call again */
static char s_last_press[16];
static const char *s_action; /* of the last press, NULL: before this start of the KVM, so nobody knows which */
static int64_t s_press_ended_us = -1; /* -1: before this start of the KVM, so nobody knows when */
static const char *s_last_setup = "";
static atomic_bool s_stop_search;
static esp_timer_handle_t s_job_timer;
static esp_timer_handle_t s_forget_timer;

static void lock(void) { xSemaphoreTake(s_lock, portMAX_DELAY); }
static void unlock(void) { xSemaphoreGive(s_lock); }

static const char *kind_name(pb_target_kind_t kind) { return kind == PB_TARGET_RELAY ? "relay" : "switchbot"; }

static void id_text(const uint8_t a[6], char out[ID_LEN])
{
    (void)snprintf(out, ID_LEN, "%02X:%02X:%02X:%02X:%02X:%02X", a[0], a[1], a[2], a[3], a[4], a[5]);
}

static esp_err_t save(const char *name, const void *data, size_t size)
{
    nvs_handle_t nvs;
    esp_err_t error = nvs_open("power_button", NVS_READWRITE, &nvs);
    if (error != ESP_OK) return error;
    error = nvs_set_blob(nvs, name, data, size);
    if (error == ESP_OK) error = nvs_commit(nvs);
    nvs_close(nvs);
    return error;
}

static void forget_record(const char *name)
{
    nvs_handle_t nvs;
    if (nvs_open("power_button", NVS_READWRITE, &nvs) != ESP_OK) return;
    if (nvs_erase_key(nvs, name) == ESP_OK) (void)nvs_commit(nvs);
    nvs_close(nvs);
}

static bool load(const char *name, void *data, size_t size)
{
    nvs_handle_t nvs;
    size_t length = size;
    if (nvs_open("power_button", NVS_READONLY, &nvs) != ESP_OK) return false;
    const bool ok = nvs_get_blob(nvs, name, data, &length) == ESP_OK && length == size;
    nvs_close(nvs);
    return ok;
}

static esp_err_t save_target(const char *name, const pb_target_t *target)
{
    const record_t record = { .version = RECORD_VERSION, .target = *target };
    return save(name, &record, sizeof(record));
}

static bool load_target(const char *name, pb_target_t *target)
{
    record_t record;
    if (!load(name, &record, sizeof(record)) || record.version != RECORD_VERSION) return false;
    *target = record.target;
    return true;
}

/* Bluetooth has steps without a time limit. Nobody may be there to pull the
 * plug, so a job that hangs restarts the KVM. Not with esp_restart(): that asks
 * the radio chip to stop Wi-Fi first, and may hang on it as well. */
static void job_stuck(void *arg)
{
    (void)arg;
    esp_system_abort("the power button's Bluetooth is stuck");
}

/* The result of a press outlives a restart of the KVM: switching the computer
 * on may be what disturbs the KVM's power. The number of the press goes with
 * it, so that a page never takes it for the result of a tap that got lost. */
typedef struct {
    uint32_t presses;
    char text[sizeof(s_last_press)];
} result_t;

/* Call with the lock held. False when a restart will forget it. */
static bool set_last_press(const char *text)
{
    result_t result = { .presses = s_presses };
    (void)strlcpy(s_last_press, text, sizeof(s_last_press));
    (void)strlcpy(result.text, text, sizeof(result.text));
    return save("result", &result, sizeof(result)) == ESP_OK;
}

static void forget_task(void *arg)
{
    (void)arg;
    lock();
    if (s_phase == PHASE_IDLE) (void)set_last_press("");
    unlock();
    vTaskDelete(NULL);
}

/* After ten minutes nobody should take an old result for a new one. */
static void forget(void *arg)
{
    (void)arg;
    (void)xTaskCreate(forget_task, "power_button", 4096, NULL, 5, NULL);
}

bool jetkvm_power_button_init(void)
{
    const esp_timer_create_args_t job_timer = { .callback = job_stuck, .name = "power_button" };
    const esp_timer_create_args_t forget_timer = { .callback = forget, .name = "power_result" };
    s_lock = xSemaphoreCreateMutex();
    if (s_lock == NULL || esp_timer_create(&job_timer, &s_job_timer) != ESP_OK ||
        esp_timer_create(&forget_timer, &s_forget_timer) != ESP_OK) return false;
    s_configured = load_target("target", &s_target);
    s_has_pending = load_target("pending", &s_pending);
    s_has_previous = load_target("previous", &s_previous);
    if (!load("shown", &s_shown, sizeof(s_shown))) s_shown = false;
    result_t result = { 0 };
    if (load("result", &result, sizeof(result))) {
        s_presses = result.presses;
        (void)strlcpy(s_last_press, result.text, sizeof(s_last_press));
    }
    if (s_last_press[0] != '\0') (void)esp_timer_start_once(s_forget_timer, RESULT_KEPT_MS * 1000ULL);
    s_available = true;
    return true;
}

bool jetkvm_power_button_available(void) { return s_available; }

bool jetkvm_power_button_shown(void) { return s_shown; }

const char *jetkvm_power_button_show(bool shown)
{
    s_shown = shown;
    /* With a flash that takes nothing any more, the owner still has to reach the button. */
    if (save("shown", &shown, sizeof(shown)) != ESP_OK) ESP_LOGW(TAG, "a restart will forget whether the panel is loaded");
    return NULL;
}

/* ---- Set up ---- */

/* A new key must never get lost between the board and us, or a press would be
 * refused with nobody there. So it is saved before the board gets it, and the
 * same board always gets the same key again. Call with the lock held. */
static const uint8_t *known_key(const uint8_t address[6])
{
    if (s_configured && s_target.kind == PB_TARGET_RELAY && memcmp(s_target.address, address, 6) == 0) return s_target.key;
    if (s_has_pending && memcmp(s_pending.address, address, 6) == 0) return s_pending.key;
    if (s_has_previous && memcmp(s_previous.address, address, 6) == 0) return s_previous.key;
    return NULL;
}

static void on_found(const pb_found_t *found)
{
    lock();
    int at = 0;
    while (at < s_found_count && memcmp(s_found[at].address, found->address, 6) != 0) ++at;
    if (at == FOUND_MAX) { /* full: the weakest makes room */
        at = 0;
        for (int i = 1; i < FOUND_MAX; ++i) if (s_found[i].rssi < s_found[at].rssi) at = i;
        if (s_found[at].rssi >= found->rssi) at = -1;
    }
    if (at >= 0) {
        s_found[at] = *found;
        /* Nobody needs to hold the button of a board that has our key. */
        if (found->kind == PB_TARGET_RELAY && known_key(found->address) != NULL) s_found[at].state = PB_FOUND_READY;
        if (at == s_found_count) s_found_count++;
    }
    unlock();
}

/* Why the relay board or the finger said no, in one word for the panel. */
static const char *refusal(const pb_target_t *target, const pb_report_t *report, const char *relay)
{
    if (target->kind == PB_TARGET_RELAY) return relay;
    if (report->last_error == PB_BOT_LOW_BATTERY) return "battery-empty";
    if (report->last_error == PB_BOT_PASSWORD) return "password";
    if (report->last_error == PB_BOT_WRONG_MODE) return "wrong-mode";
    return "finger-refused";
}

static void log_result(const char *what, const pb_report_t *report)
{
    ESP_LOGI(TAG, "%s result=%d connects=%u links=%u ms=%u error=%d starts=%u internal=%u least=%u stack=%u", what,
             report->result, report->connects, report->links, (unsigned)report->elapsed_ms, report->last_error,
             report->radio_starts, (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
             (unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL),
             (unsigned)uxTaskGetStackHighWaterMark(NULL));
}

static const char *pair_chosen(const pb_target_t *target)
{
    pb_report_t report;
    if (target->kind == PB_TARGET_RELAY) {
        if (save_target("pending", target) != ESP_OK) return "not-saved";
        lock();
        s_pending = *target;
        s_has_pending = true;
        unlock();
    }
    pb_client_pair(target, &RADIO, DEADLINE_MS, &report);
    log_result("pair", &report);
    if (report.result == PB_RESULT_REFUSED) {
        /* The board does not have this key, so nobody may be told that it is ready, not after a restart either. */
        lock();
        if (target->kind == PB_TARGET_RELAY) s_has_pending = false;
        unlock();
        if (target->kind == PB_TARGET_RELAY) forget_record("pending");
        return refusal(target, &report, "hold-button");
    }
    if (report.result != PB_RESULT_DONE) return "not-reached";
    /* The relay board that had the job until now can be taken back without
     * anybody at its button, so its key stays. */
    if (s_configured && s_target.kind == PB_TARGET_RELAY && memcmp(s_target.address, target->address, 6) != 0) {
        if (save_target("previous", &s_target) != ESP_OK) return "not-saved";
        lock();
        s_previous = s_target;
        s_has_previous = true;
        unlock();
    }
    if (save_target("target", target) != ESP_OK) return "not-saved";
    lock();
    s_target = *target;
    s_configured = true;
    s_battery = report.battery;
    s_found_count = 0; /* one stray tap in the old list would replace it */
    unlock();
    return "paired";
}

/* Call with the lock held. */
static void end_job(void)
{
    (void)esp_timer_stop(s_job_timer);
    s_phase = PHASE_IDLE;
}

static void setup_task(void *arg)
{
    (void)arg;
    const char *outcome = "";
    lock();
    const bool search = s_phase == PHASE_SEARCHING;
    (void)set_last_press(""); /* it may be about another button */
    unlock();
    if (search && !pb_client_search(&RADIO, SEARCH_MS, &s_stop_search, on_found)) outcome = "no-bluetooth";
    lock();
    const bool chosen = s_chosen;
    pb_target_t target = s_choice;
    if (search && outcome[0] == '\0' && s_found_count == 0) outcome = "nothing-found";
    if (chosen) s_phase = PHASE_PAIRING;
    unlock();
    if (chosen) outcome = pair_chosen(&target);
    lock();
    s_last_setup = outcome;
    end_job();
    unlock();
    memset(&target, 0, sizeof(target));
    vTaskDelete(NULL);
}

/* Call with the lock held and the phase idle. */
static const char *start(phase_t phase, TaskFunction_t task)
{
    s_phase = phase;
    (void)esp_timer_start_once(s_job_timer, JOB_MAX_MS * 1000ULL);
    if (xTaskCreate(task, "power_button", 5120, NULL, 5, NULL) == pdPASS) return NULL;
    end_job();
    return "Out of memory";
}

const char *jetkvm_power_button_search(void)
{
    const char *error = "Busy";
    lock();
    if (s_phase == PHASE_IDLE) {
        s_found_count = 0;
        s_chosen = false;
        s_last_setup = "";
        s_last_press[0] = '\0';
        atomic_store(&s_stop_search, false);
        error = start(PHASE_SEARCHING, setup_task);
    }
    unlock();
    return error;
}

const char *jetkvm_power_button_pair(const char *id)
{
    const char *error = "Busy";
    lock();
    if ((s_phase == PHASE_IDLE || s_phase == PHASE_SEARCHING) && !(s_phase == PHASE_SEARCHING && s_chosen)) {
        error = "Not in the list";
        for (int i = 0; i < s_found_count; ++i) {
            char text[ID_LEN];
            id_text(s_found[i].address, text);
            if (strcmp(text, id) != 0) continue;
            s_choice = (pb_target_t){ .kind = s_found[i].kind, .address_type = s_found[i].address_type };
            memcpy(s_choice.address, s_found[i].address, 6);
            const uint8_t *key = known_key(s_choice.address);
            if (key != NULL) {
                memcpy(s_choice.key, key, sizeof(s_choice.key));
            } else if (s_choice.kind == PB_TARGET_RELAY &&
                       (psa_crypto_init() != PSA_SUCCESS ||
                        psa_generate_random(s_choice.key, sizeof(s_choice.key)) != PSA_SUCCESS)) {
                error = "No random key";
                break;
            }
            s_chosen = true;
            s_last_setup = "";
            s_last_press[0] = '\0';
            error = NULL;
            if (s_phase == PHASE_SEARCHING) atomic_store(&s_stop_search, true);
            else error = start(PHASE_PAIRING, setup_task);
            break;
        }
    }
    unlock();
    return error;
}

/* ---- Press ---- */

static void press_task(void *arg)
{
    (void)arg;
    static const char *const TEXT[] = {
        [PB_RESULT_DONE] = "pressed",
        [PB_RESULT_NOT_PRESSED] = "not-pressed",
        [PB_RESULT_UNKNOWN] = "unclear",
    };
    pb_report_t report = { .result = PB_RESULT_NOT_PRESSED, .battery = -1 };
    /* If the KVM restarts in the middle of the press, nobody knows how it ended. */
    lock();
    const bool saved = set_last_press("unclear");
    unlock();
    /* Without its number on flash, the same call would press again after a
     * restart. A person's tap never comes twice, and has to work all the same. */
    if (saved || !s_once) pb_client_press(&s_target, &s_command, &RADIO, DEADLINE_MS + s_command.hold_ms, &report);
    else ESP_LOGE(TAG, "the flash does not take the number of the press: not pressed");
    log_result("press", &report);
    lock();
    (void)set_last_press(report.result == PB_RESULT_REFUSED ? refusal(&s_target, &report, "refused") : TEXT[report.result]);
    s_press_ended_us = esp_timer_get_time();
    if (report.battery >= 0) s_battery = report.battery;
    (void)esp_timer_start_once(s_forget_timer, RESULT_KEPT_MS * 1000ULL);
    end_job();
    unlock();
    vTaskDelete(NULL);
}

/* presses: what the caller takes for the number of presses, NULL when it does not say. */
static const char *press(const char *action, const uint32_t *presses)
{
    const bool is_long = strcmp(action, "power-long") == 0;
    if (!is_long && strcmp(action, "power-short") != 0) return "Unknown power action";
    const char *error = "Busy";
    lock();
    if (!s_configured) {
        error = "No power button is set up";
    } else if (presses != NULL && *presses != s_presses) {
        error = "The number of presses has changed";
    } else if (s_phase == PHASE_IDLE) {
        s_command = (pb_command_t){
            .op = is_long ? PB_OP_LONG : PB_OP_SHORT,
            .hold_ms = is_long ? LONG_MS : SHORT_MS,
            .id = (((uint64_t)esp_random() << 32) | esp_random()) | 1U,
        };
        s_once = presses != NULL;
        error = start(PHASE_PRESSING, press_task); /* the task waits for the lock */
        if (error == NULL) {
            s_presses++;
            s_action = is_long ? "power-long" : "power-short";
            s_last_press[0] = '\0';
            s_last_setup = "";
            s_found_count = 0;
            (void)esp_timer_stop(s_forget_timer);
        }
    }
    unlock();
    return error;
}

const char *jetkvm_power_button_press(const char *action) { return press(action, NULL); }

const char *jetkvm_power_button_press_once(const char *action, uint32_t presses) { return press(action, &presses); }

/* ---- For the panel and for AI agents ---- */

static const char *const PHASE[] = { "idle", "searching", "pairing", "pressing" };

void jetkvm_power_button_state(jetkvm_power_button_state_t *state)
{
    lock();
    *state = (jetkvm_power_button_state_t){ .paired = s_configured, .phase = PHASE[s_phase], .presses = s_presses, .seconds_ago = -1 };
    /* While it presses, "unclear" only stands by for a restart. */
    if (s_phase != PHASE_PRESSING) (void)strlcpy(state->last_press, s_last_press, sizeof(state->last_press));
    if (s_phase == PHASE_PRESSING || s_last_press[0] != '\0') state->action = s_action;
    if (state->last_press[0] != '\0' && s_press_ended_us >= 0) {
        state->seconds_ago = (int32_t)((esp_timer_get_time() - s_press_ended_us) / 1000000);
    }
    unlock();
}

void jetkvm_power_button_describe(char *json, size_t size)
{
    static const char *const STATE[] = { "ready", "hold-button", "switch-mode", "password" };
    char id[ID_LEN];
    lock();
    size_t used = (size_t)snprintf(json, size, "{\"phase\":\"%s\",\"presses\":%u,\"lastPress\":\"%s\",\"lastSetup\":\"%s\",\"button\":",
                                   PHASE[s_phase], (unsigned)s_presses, s_last_press, s_last_setup);
    if (s_configured) {
        id_text(s_target.address, id);
        used += (size_t)snprintf(json + used, size - used, "{\"id\":\"%s\",\"kind\":\"%s\",\"battery\":%d}",
                                 id, kind_name(s_target.kind), s_battery);
    } else {
        used += (size_t)snprintf(json + used, size - used, "null");
    }
    used += (size_t)snprintf(json + used, size - used, ",\"found\":[");
    for (int i = 0; i < s_found_count && size - used > 128; ++i) {
        id_text(s_found[i].address, id);
        used += (size_t)snprintf(json + used, size - used,
                                 "%s{\"id\":\"%s\",\"kind\":\"%s\",\"state\":\"%s\",\"rssi\":%d,\"battery\":%d}",
                                 i > 0 ? "," : "", id, kind_name(s_found[i].kind), STATE[s_found[i].state],
                                 s_found[i].rssi, s_found[i].battery);
    }
    (void)snprintf(json + used, size - used, "]}");
    unlock();
}
