/* The KVM, the relay board, a SwitchBot finger and the radio between them, in
 * made-up time. The firmware runs on it unchanged.
 *
 * Every task is a coroutine: one runs until it waits. So the same faults
 * always lead to the same run, and minutes take less than a millisecond. What
 * needs two things at the same instant cannot be seen here. */
#define _GNU_SOURCE /* for ucontext and _setjmp, with the next line on a Mac */
#define _XOPEN_SOURCE 700
#include "sim.h"

#include <setjmp.h>
#include <stdarg.h>
#include <stdio.h>
#include <ucontext.h>

#include "fake.h"
#include "jetkvm_power_button.h"
#include "pb_board.h"
#include "pb_proto.h"

#define FOREVER INT64_MAX
#define TASKS 24
#define STACK (64 * 1024)
#define LINKS 32

/* as long as on the real radio */
#define WAY_MS 45         /* one message, one way */
#define LINK_GONE_MS 4000 /* until a side notices that the other one is gone */
#define SILENCE_MS 60000  /* longer than the KVM tries */

struct sim sim;
bool verbose;

void reset_board(void);
void reset_client(void);
void reset_button(void);

struct event {
    struct event *next;
    int64_t due;
    int device, life;
    void (*fire)(void *);
    void *arg;
    struct event **owner; /* cleared when the time has come */
};

struct fake_task {
    jmp_buf base, place; /* where its stack starts, and where it waits */
    TaskFunction_t run;
    void *arg;
    int device;
    bool alive, begun, stuck;
    int64_t wake;
    struct fake_sem *waits_for;
    int notes;
};

/* one Bluetooth connection */
struct link {
    uint16_t conn;
    bool finger;      /* else the relay board */
    bool up[2];       /* what KVM and board believe */
    bool dying;       /* nothing gets through any more */
    int64_t died;
    bool deaf[2];     /* this side never hears of the end */
    bool encrypted;
    ble_gap_event_fn *cb; /* the KVM's */
    void *arg;
    struct question *open; /* asked by the KVM and not answered yet */
    struct event *news;    /* until then the board's program does not know of it */
};

struct question {
    enum { SERVICE, PARTS, DESCRIPTORS, READ, WRITE, ENCRYPT } kind;
    const char *name;
    struct link *link;
    uint16_t handle;
    const ble_uuid_t *uuid;
    struct os_mbuf om;
    void (*cb)(void);
    void *arg;
    int fault, status;
};

struct attempt { ble_gap_event_fn *cb; void *arg; int64_t until; struct link *link; ble_addr_t peer; bool finger, stuck; };
struct scan { ble_gap_event_fn *cb; void *arg; int64_t until; };

/* the Bluetooth program (NimBLE) of one device */
struct host { struct ble_hs_settings cfg; bool on, running, synced, stuck; SemaphoreHandle_t stop; };

/* the rest of what one run remembers */
static struct {
    size_t used;
    struct event *events, *spare;
    uint64_t random;
    uint8_t sign_key[16];
    bool relay_closed;
    int64_t closed_at;
    int64_t silent_until;
    int64_t finger_busy_until;
    bool timers_busy[2];
    struct flash other_board; /* what the board that is not there has saved */
    bool swapped;
    struct host host[2];
    struct link links[LINKS];
    struct link *stranger;
    uint16_t next_conn;
    struct attempt *attempt;
    struct scan *scan;
    const struct ble_gatt_svc_def *services;
    ble_gap_event_fn *board_cb;
    bool advertising, advert_broken;
    struct ble_hs_adv_fields advert;
    uint8_t advert_data[PB_ADV_LEN];
} w;

static struct fake_task tasks[TASKS];
static char stacks[TASKS][STACK];
static jmp_buf scheduler;
static struct fake_task *running;

static void power_cut(int device, int64_t off_ms);

/* ---- Log ---- */

static void print(const char *who, const char *format, va_list args)
{
    printf("  %9.3f s  %s", (double)sim.now / 1000, who);
    vprintf(format, args);
    printf("\n");
}

void say(const char *format, ...)
{
    if (!verbose) return;
    va_list args;
    va_start(args, format);
    print("", format, args);
    va_end(args);
}

void fake_log(const char *tag, const char *format, ...)
{
    (void)tag;
    if (!verbose) return;
    va_list args;
    va_start(args, format);
    print(running->device == KVM ? "  KVM: " : "  board: ", format, args);
    va_end(args);
}

void broken(const char *format, ...)
{
    if (sim.wrong[0] != '\0') return;
    va_list args;
    va_start(args, format);
    (void)vsnprintf(sim.wrong, sizeof(sim.wrong), format, args);
    va_end(args);
    say("WRONG: %s", sim.wrong);
    verbose = false; /* what follows no longer matters */
}

/* ---- Time, events and tasks ---- */

/* Memory until the end of the run. */
static void *keep(const void *data, size_t size)
{
    static _Alignas(16) char memory[4 << 20];
    if (w.used + size > sizeof(memory)) { fprintf(stderr, "out of memory\n"); abort(); }
    void *copy = memory + w.used;
    w.used += (size + 15) & ~(size_t)15;
    return memcpy(copy, data, size);
}

static struct event *later(int64_t ms, int device, void (*fire)(void *), void *arg)
{
    const struct event e = { .due = sim.now + ms, .device = device, .fire = fire, .arg = arg,
                             .life = device == WORLD ? 0 : sim.device[device].life };
    struct event *mine = w.spare;
    if (mine != NULL) { w.spare = mine->next; *mine = e; } else mine = keep(&e, sizeof(e));
    struct event **at = &w.events;
    while (*at != NULL && (*at)->due <= mine->due) at = &(*at)->next;
    mine->next = *at;
    *at = mine;
    return mine;
}

/* ucontext gives every task its stack, once. After that setjmp switches: it
 * asks nothing of the kernel and is ten times faster. */
static void leave(void) { if (_setjmp(running->place) == 0) _longjmp(scheduler, 1); }

static ucontext_t program;
static void enter(int slot)
{
    struct fake_task *mine = &tasks[slot];
    if (_setjmp(mine->base) == 0) setcontext(&program);
    mine->run(mine->arg);
    mine->alive = false;
    leave();
}

static void make_stacks(void)
{
    static ucontext_t first;
    for (volatile int i = 0; i < TASKS; ++i) {
        getcontext(&first);
        first.uc_stack.ss_sp = stacks[i];
        first.uc_stack.ss_size = STACK;
        makecontext(&first, (void (*)(void))enter, 1, i);
        swapcontext(&program, &first);
    }
}

static struct fake_task *new_task(int device, TaskFunction_t run, void *arg)
{
    for (struct fake_task *t = tasks; t < tasks + TASKS; ++t) {
        if (t->alive || t == running) continue;
        t->run = run;
        t->arg = arg;
        t->device = device;
        t->alive = true;
        t->begun = t->stuck = false;
        t->wake = sim.now;
        t->waits_for = NULL;
        t->notes = 0;
        return t;
    }
    fprintf(stderr, "too many tasks\n");
    abort();
}

void sim_task(int device, void (*run)(void *), void *arg) { (void)new_task(device, run, arg); }

static void resume(struct fake_task *task)
{
    const bool begun = task->begun;
    task->begun = true;
    running = task;
    if (_setjmp(scheduler) == 0) _longjmp(begun ? task->place : task->base, 1);
    running = NULL;
}

static void fire_first(void)
{
    const struct event e = *w.events;
    struct event *gone = w.events;
    w.events = gone->next;
    gone->next = w.spare;
    w.spare = gone;
    if (e.owner != NULL) *e.owner = NULL;
    if (e.fire == NULL) return;
    if (e.device == WORLD) e.fire(e.arg);
    else if (sim.device[e.device].on && sim.device[e.device].life == e.life) (void)new_task(e.device, e.fire, e.arg);
}

bool sim_run(int64_t ms, bool (*done)(void))
{
    const int64_t end = sim.now + ms;
    for (;;) {
        if (done != NULL && done()) return true;
        struct fake_task *next = NULL;
        int64_t due = FOREVER;
        for (struct fake_task *t = tasks; t < tasks + TASKS; ++t) {
            if (t->alive && t->wake < due) { next = t; due = t->wake; }
        }
        const bool event = w.events != NULL && w.events->due < due;
        if (event) due = w.events->due;
        if (due > end) { sim.now = end; return false; }
        if (due > sim.now) sim.now = due;
        if (event) fire_first();
        else resume(next);
    }
}

static void wait_until(int64_t time)
{
    running->wake = running->stuck ? FOREVER : time;
    leave();
}

static int64_t after(TickType_t ms) { return ms == portMAX_DELAY ? FOREVER : sim.now + ms; }

int xTaskCreate(TaskFunction_t run, const char *name, uint32_t stack, void *arg, unsigned priority, TaskHandle_t *out)
{
    (void)name; (void)stack; (void)priority;
    struct fake_task *task = new_task(running->device, run, arg);
    if (out != NULL) *out = task;
    return pdPASS;
}

void vTaskDelete(TaskHandle_t task)
{
    if (task != NULL && task != running) { task->alive = false; return; }
    running->alive = false;
    leave();
}

void vTaskDelay(TickType_t ms) { wait_until(after(ms)); }

void xTaskNotifyGive(TaskHandle_t task)
{
    task->notes++;
    task->wake = sim.now;
}

uint32_t ulTaskNotifyTake(int clear, TickType_t ms)
{
    (void)clear;
    const int64_t until = after(ms);
    while (running->notes == 0 && sim.now < until) wait_until(until);
    const int notes = running->notes;
    running->notes = 0;
    return (uint32_t)notes;
}

struct fake_sem { int count; };
static SemaphoreHandle_t new_sem(int count) { return keep(&(struct fake_sem){ count }, sizeof(struct fake_sem)); }
SemaphoreHandle_t xSemaphoreCreateMutex(void) { return new_sem(1); }
SemaphoreHandle_t xSemaphoreCreateBinary(void) { return new_sem(0); }

int xSemaphoreTake(SemaphoreHandle_t sem, TickType_t ms)
{
    const int64_t until = after(ms);
    while (sem->count == 0) {
        if (sim.now >= until) return pdFALSE;
        running->waits_for = sem;
        wait_until(until);
        running->waits_for = NULL;
    }
    sem->count = 0;
    return pdTRUE;
}

int xSemaphoreGive(SemaphoreHandle_t sem)
{
    sem->count = 1;
    for (struct fake_task *t = tasks; t < tasks + TASKS; ++t) {
        if (t->alive && t->waits_for == sem && !t->stuck) t->wake = sim.now;
    }
    return pdTRUE;
}

struct fake_timer { esp_timer_create_args_t args; struct event *event; };

int64_t esp_timer_get_time(void) { return (sim.now - sim.device[running->device].born) * 1000; }

esp_err_t esp_timer_create(const esp_timer_create_args_t *args, esp_timer_handle_t *out)
{
    *out = keep(&(struct fake_timer){ .args = *args }, sizeof(struct fake_timer));
    return ESP_OK;
}

/* One that can be called off as long as *owner is not NULL. */
static void own(struct event **owner, struct event *event)
{
    *owner = event;
    event->owner = owner;
}

static void call_off(struct event **owner)
{
    (*owner)->fire = NULL;
    (*owner)->owner = NULL;
    *owner = NULL;
}

/* All timers of a device share one task: a callback that waits holds up the others. */
static void timer_due(void *arg)
{
    struct fake_timer *timer = arg;
    bool *busy = &w.timers_busy[running->device];
    if (*busy) { own(&timer->event, later(10, running->device, timer_due, timer)); return; }
    *busy = true;
    timer->args.callback(timer->args.arg);
    *busy = false;
}

esp_err_t esp_timer_start_once(esp_timer_handle_t timer, uint64_t us)
{
    if (timer->event != NULL) return ESP_ERR_INVALID_STATE;
    if (strcmp(timer->args.name, "pb_guard") == 0 && FAULT("guard timer", "!does not start")) return ESP_FAIL;
    own(&timer->event, later((int64_t)(us / 1000), running->device, timer_due, timer));
    return ESP_OK;
}

esp_err_t esp_timer_stop(esp_timer_handle_t timer)
{
    if (timer->event == NULL) return ESP_ERR_INVALID_STATE;
    call_off(&timer->event);
    return ESP_OK;
}

bool esp_timer_is_active(esp_timer_handle_t timer) { return timer->event != NULL; }

uint32_t esp_random(void)
{
    w.random = w.random * 6364136223846793005ULL + 1442695040888963407ULL;
    return (uint32_t)(w.random >> 32);
}

/* ---- Flash: a record is either the old or the new one, see nvs_cut.cpp ---- */

static struct flash *flash(void) { return &sim.device[running->device].flash; }

/* One device uses one name space here. */
esp_err_t nvs_open(const char *space, nvs_open_mode_t mode, nvs_handle_t *out)
{
    (void)space;
    *out = 1;
    return mode == NVS_READONLY && flash()->records == 0 ? ESP_ERR_NVS_NOT_FOUND : ESP_OK;
}

void nvs_close(nvs_handle_t nvs) { (void)nvs; }
esp_err_t nvs_commit(nvs_handle_t nvs) { (void)nvs; return ESP_OK; }

static int record_of(const char *key)
{
    for (int i = 0; i < flash()->records; ++i) if (strcmp(flash()->record[i].key, key) == 0) return i;
    return -1;
}

esp_err_t nvs_set_blob(nvs_handle_t nvs, const char *key, const void *data, size_t length)
{
    (void)nvs;
    const bool board = running->device == BOARD;
    char where[60] = "";
    if (sim.faulty) (void)snprintf(where, sizeof(where), "%s saves \"%s\"", board ? "board" : "KVM", key);
    const char *const faults[] = {
        "!power cut just before", "!power cut just after",
        board ? "fails" : "!fails", /* the board says "busy" then, and the KVM asks again */
        "!never comes to an end", "the board's clock jumps back to 0", /* only the board */
    };
    const int f = fault(where, faults, board ? 5 : 3);
    if (f == 1) power_cut(running->device, 1000);
    if (f == 4) { /* and the task keeps the lock: NimBLE's task hangs as well, now or with the next question */
        sim.board_ill = w.host[BOARD].stuck = running->stuck = true;
        wait_until(FOREVER);
    }
    if (f == 5) sim.device[BOARD].born = sim.now;
    if (f == 3 && !board && strcmp(key, "result") == 0) sim.result_lost = true;
    if (f == 3) return ESP_FAIL;
    struct flash *mine = flash();
    int at = record_of(key);
    if (at < 0) at = mine->records++;
    if (at >= (int)(sizeof(mine->record) / sizeof(mine->record[0])) || length > sizeof(mine->record[0].data)) abort();
    (void)snprintf(mine->record[at].key, sizeof(mine->record[at].key), "%s", key);
    memcpy(mine->record[at].data, data, length);
    mine->record[at].length = length;
    if (f == 2) power_cut(running->device, 1000);
    return ESP_OK;
}

esp_err_t nvs_get_blob(nvs_handle_t nvs, const char *key, void *data, size_t *length)
{
    (void)nvs;
    const int at = record_of(key);
    if (at < 0) return ESP_ERR_NVS_NOT_FOUND;
    if (flash()->record[at].length > *length) return ESP_FAIL;
    *length = flash()->record[at].length;
    memcpy(data, flash()->record[at].data, *length);
    return ESP_OK;
}

/* Only the KVM deletes something. */
esp_err_t nvs_erase_key(nvs_handle_t nvs, const char *key)
{
    (void)nvs;
    char where[60] = "";
    if (sim.faulty) (void)snprintf(where, sizeof(where), "KVM deletes \"%s\"", key);
    const int f = FAULT(where, "!power cut just before", "!power cut just after", "!fails");
    if (f == 1) power_cut(running->device, 1000);
    if (f == 3) return ESP_FAIL;
    const int at = record_of(key);
    if (at < 0) return ESP_ERR_NVS_NOT_FOUND;
    struct flash *mine = flash();
    mine->record[at] = mine->record[--mine->records];
    if (f == 2) power_cut(running->device, 1000);
    return ESP_OK;
}

/* ---- The relay ---- */

static void relay_opens(void)
{
    w.relay_closed = sim.pressing = false;
    sim.press_ms = (int)(sim.now - w.closed_at);
    say("relay opens after %d ms", sim.press_ms);
}

static void cut_board(void *arg) { (void)arg; power_cut(BOARD, 1000); }

esp_err_t gpio_config(const gpio_config_t *config) { (void)config; return ESP_OK; }
esp_err_t gpio_set_direction(int pin, int mode) { (void)pin; (void)mode; return ESP_OK; }
esp_err_t gpio_hold_en(int pin) { (void)pin; return ESP_OK; }
esp_err_t gpio_hold_dis(int pin) { (void)pin; return ESP_OK; }

esp_err_t gpio_set_level(int pin, uint32_t level)
{
    (void)pin;
    if (level != 0 && !w.relay_closed) {
        w.relay_closed = sim.pressing = true;
        sim.press_cut = false;
        sim.presses++;
        w.closed_at = sim.now;
        say("relay closes");
        switch (FAULT("relay closes", "!power cut of the board at once", "!power cut of the board after 0.25 s",
                      "!power cut of the board after 0.499 s", "!the board's task gets stuck")) {
        case 1: cut_board(NULL); break;
        case 2: (void)later(250, WORLD, cut_board, NULL); break;
        case 3: (void)later(499, WORLD, cut_board, NULL); break;
        case 4: sim.board_ill = running->stuck = true; break;
        }
    } else if (level == 0 && w.relay_closed) {
        relay_opens();
    }
    return ESP_OK;
}

/* ---- Signatures ---- */

psa_status_t psa_crypto_init(void) { return PSA_SUCCESS; }
psa_status_t psa_destroy_key(psa_key_id_t id) { (void)id; return PSA_SUCCESS; }

psa_status_t psa_import_key(const psa_key_attributes_t *attributes, const uint8_t *key, size_t length, psa_key_id_t *out)
{
    (void)attributes;
    memcpy(w.sign_key, key, length);
    *out = 1;
    return PSA_SUCCESS;
}

psa_status_t psa_mac_compute(psa_key_id_t id, int algorithm, const uint8_t *in, size_t length,
                             uint8_t *mac, size_t size, size_t *mac_length)
{
    (void)id; (void)algorithm;
    uint64_t mix = 14695981039346656037ULL;
    for (size_t i = 0; i < sizeof(w.sign_key) + length; ++i) {
        mix = (mix ^ (i < sizeof(w.sign_key) ? w.sign_key[i] : in[i - sizeof(w.sign_key)])) * 1099511628211ULL;
    }
    mix ^= mix >> 29;
    memset(mac, 0, size);
    memcpy(mac, &mix, sizeof(mix));
    *mac_length = size;
    return PSA_SUCCESS;
}

psa_status_t psa_generate_random(uint8_t *out, size_t length)
{
    for (size_t i = 0; i < length; ++i) out[i] = (uint8_t)esp_random();
    return PSA_SUCCESS;
}

/* ---- Bluetooth on and off ---- */

static struct host *host(void) { return &w.host[running->device]; }
struct ble_hs_settings *fake_ble_hs_cfg(void) { return &host()->cfg; }
int ble_hs_synced(void) { return host()->synced; }
int ble_hs_util_ensure_addr(int prefer_random) { (void)prefer_random; return 0; }
int ble_hs_id_infer_auto(int privacy, uint8_t *type) { (void)privacy; *type = 0; return 0; }
void ble_svc_gap_init(void) {}
void ble_svc_gatt_init(void) {}
int ble_svc_gap_device_name_set(const char *name) { (void)name; return 0; }
int ble_gatts_count_cfg(const struct ble_gatt_svc_def *services) { (void)services; return 0; }
int ble_gatts_add_svcs(const struct ble_gatt_svc_def *services) { w.services = services; return 0; }

esp_err_t jetkvm_c5_wifi_bt_acquire(void) { return FAULT("Bluetooth on", "radio chip does not start") ? ESP_FAIL : ESP_OK; }
void jetkvm_c5_wifi_bt_release(void) {}

esp_err_t nimble_port_init(void)
{
    if (host()->on) return ESP_ERR_INVALID_STATE;
    host()->on = true;
    host()->synced = false;
    host()->stop = xSemaphoreCreateBinary();
    return ESP_OK;
}

static void sync(void *arg)
{
    (void)arg;
    if (!host()->running) return;
    host()->synced = true;
    host()->cfg.sync_cb();
}

void nimble_port_freertos_init(TaskFunction_t host_task)
{
    const int f = running->device == BOARD ? 0 : FAULT("Bluetooth on", "its task does not start", "it does not get ready");
    if (f == 1) return;
    host()->running = true;
    (void)new_task(running->device, host_task, NULL);
    if (f == 0) (void)later(200, running->device, sync, NULL);
}

void nimble_port_run(void)
{
    (void)xSemaphoreTake(host()->stop, portMAX_DELAY);
    host()->running = false;
}

void nimble_port_freertos_deinit(void) { vTaskDelete(NULL); }

static void end_link(struct link *link, int64_t kvm_ms, int64_t board_ms);

int nimble_port_stop(void)
{
    const int device = running->device;
    /* without its task NimBLE waits for ever here */
    const bool hangs = !host()->running || FAULT("Bluetooth off", "!never comes to an end");
    if (hangs) {
        sim.hung = true;
        (void)xSemaphoreTake(xSemaphoreCreateBinary(), portMAX_DELAY);
    }
    w.attempt = NULL;
    w.scan = NULL;
    for (int i = 0; i < LINKS; ++i) if (w.links[i].up[device]) end_link(&w.links[i], 50, 60);
    vTaskDelay(100);
    for (int i = 0; i < LINKS; ++i) w.links[i].up[device] = false;
    host()->synced = false;
    (void)xSemaphoreGive(host()->stop);
    return 0;
}

esp_err_t nimble_port_deinit(void)
{
    if (host()->running) broken("Bluetooth is freed while its task still runs");
    host()->on = false;
    return ESP_OK;
}

/* Something that NimBLE's own task has to do. */
struct ble_npl_eventq *nimble_port_get_dflt_eventq(void) { return NULL; }
void ble_npl_event_init(struct ble_npl_event *event, void (*fn)(struct ble_npl_event *event), void *arg)
{
    *event = (struct ble_npl_event){ fn, arg };
}

static void own_task_does(void *arg)
{
    struct ble_npl_event *event = arg;
    if (host()->running && !host()->stuck) event->fn(event);
}

void ble_npl_eventq_put(struct ble_npl_eventq *queue, struct ble_npl_event *event)
{
    (void)queue;
    if (!host()->stuck && FAULT("board looks after NimBLE's task", "!it hangs until the board restarts")) {
        sim.board_ill = host()->stuck = true;
    }
    (void)later(1, running->device, own_task_does, event);
}

/* ---- Connections ---- */

struct gap_call { ble_gap_event_fn *cb; void *arg; struct ble_gap_event event; };
static void gap_now(void *arg)
{
    struct gap_call *call = arg;
    if (host()->running) (void)call->cb(&call->event, call->arg);
}

static struct link *link_of(uint16_t conn)
{
    struct link *link = &w.links[conn % LINKS];
    return conn != 0 && link->conn == conn ? link : NULL;
}

static void answer_now(struct question *q);

/* This side hears that the link is gone. */
static void down(void *arg)
{
    struct link *link = arg;
    const int device = running->device;
    if (!link->up[device] || link->deaf[device]) return;
    link->up[device] = false;
    if (!host()->running || host()->stuck) return;
    struct ble_gap_event event = { .type = BLE_GAP_EVENT_DISCONNECT, .disconnect = {
        .reason = BLE_HS_HCI_ERR(BLE_ERR_CONN_SPVN_TMO), .conn = { link->conn } } };
    if (device == BOARD) {
        if (link->news != NULL) { /* NimBLE says that it failed, and nothing else */
            call_off(&link->news);
            event = (struct ble_gap_event){ .type = BLE_GAP_EVENT_CONNECT, .connect = { BLE_HS_EAGAIN, link->conn } };
        }
        (void)w.board_cb(&event, NULL);
        return;
    }
    if (link->open != NULL) {
        struct question *q = link->open;
        link->open = NULL;
        q->status = BLE_HS_ENOTCONN;
        answer_now(q);
    }
    (void)link->cb(&event, link->arg);
}

static void end_link(struct link *link, int64_t kvm_ms, int64_t board_ms)
{
    if (link->dying) return;
    link->dying = true;
    link->died = sim.now;
    if (link->up[KVM]) (void)later(kvm_ms, KVM, down, link);
    if (link->up[BOARD]) (void)later(board_ms, BOARD, down, link);
}

/* Nobody hears anybody for a while. */
static void silence(void)
{
    w.silent_until = sim.now + SILENCE_MS;
    for (int i = 0; i < LINKS; ++i) if (w.links[i].conn != 0) end_link(&w.links[i], LINK_GONE_MS, LINK_GONE_MS);
}

static void connect_answer(void *arg)
{
    struct attempt *a = arg;
    if (w.attempt != a) return;
    w.attempt = NULL;
    struct ble_gap_event event = { .type = BLE_GAP_EVENT_CONNECT, .connect = { .status = BLE_HS_ETIMEOUT } };
    if (a->link != NULL) {
        event.connect.conn_handle = a->link->conn;
        event.connect.status = a->link->dying ? BLE_HS_HCI_ERR(BLE_ERR_CONN_ESTABLISHMENT) : 0;
        if (a->link->dying) a->link->up[KVM] = false;
    }
    (void)a->cb(&event, a->arg);
}

static void board_connected(void *arg)
{
    const struct link *link = arg;
    struct ble_gap_event event = { .type = BLE_GAP_EVENT_CONNECT, .connect = { .status = 0, .conn_handle = link->conn } };
    if (!host()->stuck) (void)w.board_cb(&event, NULL);
}

bool board_visible(void) { return w.advertising && !sim.board_deaf; }

bool board_window_open(void)
{
    uint8_t flags = 0;
    return pb_adv_decode(w.advert_data, sizeof(w.advert_data), &flags) && (flags & PB_ADV_OPEN) != 0;
}

static const ble_addr_t BOARD_ADDRESS[] = { { 0, { 0x01, 0, 0, 0, 0, 0xB0 } }, { 0, { 0x03, 0, 0, 0, 0, 0xB0 } } };
static const ble_addr_t FINGER_ADDRESS = { 1, { 0x02, 0, 0, 0, 0, 0xF0 } };
static bool same(const ble_addr_t *a, const ble_addr_t *b) { return memcmp(a, b, sizeof(*a)) == 0; }

static bool is_there(const struct attempt *a)
{
    if (sim.now < w.silent_until) return false;
    return a->finger ? sim.finger_there : board_visible() && same(&a->peer, &BOARD_ADDRESS[w.swapped]);
}

static void try_connect(void *arg)
{
    struct attempt *a = arg;
    if (w.attempt != a || a->stuck) return;
    if (sim.now >= a->until) { (void)later(0, KVM, connect_answer, a); return; }
    int f = 0;
    bool there = is_there(a);
    if (there) {
        f = FAULT("KVM connects", "nobody answers", "!radio silent for 60 s", "fails at once", "KVM's radio chip never answers",
                  "!power cut of the KVM", "!power cut of the board", "board's program hears of it 0.3 s late",
                  "board's program hears of it 0.5 s late");
        if (f == 1) { (void)later(a->until - sim.now, KVM, connect_answer, a); return; }
        if (f == 2) silence();
        if (f == 4) { a->stuck = true; return; }
        if (f == 5) { power_cut(KVM, 1000); return; }
        if (f == 6) power_cut(BOARD, 1000);
        there = f != 2 && f != 6;
    }
    if (!there) { (void)later(100, WORLD, try_connect, a); return; }

    const uint16_t conn = ++w.next_conn;
    struct link *link = &w.links[conn % LINKS];
    *link = (struct link){ .conn = conn, .finger = a->finger, .up = { true, !a->finger }, .cb = a->cb, .arg = a->arg };
    a->link = link;
    say("connected to the %s", a->finger ? "finger" : "board");
    (void)later(f == 3 ? 300 : 10, KVM, connect_answer, a);
    if (!a->finger) {
        w.advertising = false;
        own(&link->news, later(f == 7 ? 300 : f == 8 ? 500 : 0, BOARD, board_connected, link));
    }
    if (f == 3) end_link(link, LINK_GONE_MS, 300);
}

int ble_gap_connect(uint8_t own, const ble_addr_t *peer, int32_t ms, const struct ble_gap_conn_params *params,
                    ble_gap_event_fn *cb, void *arg)
{
    (void)own; (void)params;
    struct attempt a = { .cb = cb, .arg = arg, .until = sim.now + ms, .peer = *peer, .finger = same(peer, &FINGER_ADDRESS) };
    const bool board = same(peer, &BOARD_ADDRESS[0]) || same(peer, &BOARD_ADDRESS[1]);
    if (!a.finger && !board) broken("the KVM connects to an unknown address");
    w.attempt = keep(&a, sizeof(a));
    (void)later(100, WORLD, try_connect, w.attempt);
    return 0;
}

static void stranger_failed(void *arg)
{
    const struct link *link = arg;
    struct ble_gap_event event = { .type = BLE_GAP_EVENT_CONNECT, .connect = { BLE_HS_EAGAIN, link->conn } };
    (void)w.board_cb(&event, NULL);
}

void sim_stranger(bool failed)
{
    const uint16_t conn = ++w.next_conn;
    w.stranger = &w.links[conn % LINKS];
    *w.stranger = (struct link){ .conn = conn, .up = { false, true } };
    w.advertising = false;
    say("a stranger connects%s", failed ? ", and the board is told that it failed" : "");
    (void)later(0, BOARD, failed ? stranger_failed : board_connected, w.stranger);
}

bool sim_stranger_there(void) { return w.stranger != NULL && w.stranger->up[BOARD]; }

int ble_gap_conn_active(void) { return w.attempt != NULL; }
int ble_gap_conn_cancel(void)
{
    if (w.attempt != NULL && !w.attempt->stuck) w.attempt = NULL;
    return 0;
}

int ble_gap_terminate(uint16_t conn, uint8_t reason)
{
    (void)reason;
    struct link *link = link_of(conn);
    const int device = running->device;
    if (link == NULL || !link->up[device]) return BLE_HS_ENOTCONN;
    if (link->dying) return 0; /* the end is on its way, or this side is deaf */
    const int f = device == BOARD ? 0 : FAULT("KVM closes the connection", "goodbye lost", "KVM never hears that it is closed",
                                              "board never hears that it is closed");
    if (f >= 2) link->deaf[f == 2 ? KVM : BOARD] = true;
    if (f == 3) sim.board_ill = true;
    if (f == 1) end_link(link, 50, LINK_GONE_MS);
    else end_link(link, device == KVM ? 50 : 60, device == KVM ? 60 : 50);
    return 0;
}

bool board_has_dead_link(int64_t ms)
{
    for (int i = 0; i < LINKS; ++i) {
        if (w.links[i].up[BOARD] && w.links[i].dying && sim.now - w.links[i].died > ms) return true;
    }
    return false;
}

/* ---- Questions of the KVM and their answers ---- */

int ble_uuid_cmp(const ble_uuid_t *a, const ble_uuid_t *b) { return memcmp(a, b, sizeof(ble_uuid128_t)); }
uint16_t ble_uuid_u16(const ble_uuid_t *uuid) { return uuid->type == 16 ? BLE_GATT_DSC_CLT_CFG_UUID16 : 0; }

int ble_hs_mbuf_to_flat(const struct os_mbuf *om, void *flat, uint16_t max, uint16_t *length)
{
    const uint16_t n = om->len < max ? om->len : max;
    memcpy(flat, om->data, n);
    if (length != NULL) *length = n;
    return om->len > max ? BLE_HS_EBADDATA : 0;
}

int os_mbuf_append(struct os_mbuf *om, const void *data, uint16_t length)
{
    if (om->len + length > (int)sizeof(om->data)) return BLE_HS_EBADDATA;
    memcpy(om->data + om->len, data, length);
    om->len += length;
    return 0;
}

#define BOT_UUID(a, b) \
    BLE_UUID128_INIT(0x1b, 0xc5, 0xd5, 0xa5, 0x02, 0x00, 0xb8, 0x9f, 0xe6, 0x11, 0x4d, 0x22, a, b, 0xa2, 0xcb)
static const ble_uuid128_t BOT_SERVICE = BOT_UUID(0x00, 0x0d);
static const ble_uuid128_t BOT_PARTS[] = { BOT_UUID(0x02, 0x00), BOT_UUID(0x03, 0x00) };
#define FIRST_HANDLE 10
#define NOTIFY_HANDLE 12     /* the finger's second part */
#define NOTIFY_SWITCH 13     /* and the switch for its notifications */

/* Gives the KVM what it asked for. */
static void answer_now(struct question *q)
{
    const uint16_t conn = q->link->conn;
    struct ble_gatt_error status = { (uint16_t)q->status }, end = { BLE_HS_EDONE };
    const bool good = q->status == 0;
    switch (q->kind) {
    case ENCRYPT: {
        struct ble_gap_event event = { .type = BLE_GAP_EVENT_ENC_CHANGE, .enc_change = { q->status, conn } };
        (void)q->link->cb(&event, q->link->arg);
        break;
    }
    case SERVICE: {
        ble_gatt_disc_svc_fn *cb = (ble_gatt_disc_svc_fn *)q->cb;
        const struct ble_gatt_svc service = { FIRST_HANDLE, FIRST_HANDLE + 5 };
        const ble_uuid_t *offered = q->link->finger ? &BOT_SERVICE.u : w.services[0].uuid;
        if (good && ble_uuid_cmp(q->uuid, offered) == 0) (void)cb(conn, &status, &service, q->arg);
        (void)cb(conn, good ? &end : &status, NULL, q->arg);
        break;
    }
    case PARTS: {
        ble_gatt_chr_fn *cb = (ble_gatt_chr_fn *)q->cb;
        for (int i = 0; good && (q->link->finger ? i < 2 : w.services[0].characteristics[i].uuid != NULL); ++i) {
            struct ble_gatt_chr part = { .val_handle = (uint16_t)(FIRST_HANDLE + 1 + i) };
            part.uuid = q->link->finger ? BOT_PARTS[i] : *(const ble_uuid128_t *)w.services[0].characteristics[i].uuid;
            (void)cb(conn, &status, &part, q->arg);
        }
        (void)cb(conn, good ? &end : &status, NULL, q->arg);
        break;
    }
    case DESCRIPTORS: {
        ble_gatt_dsc_fn *cb = (ble_gatt_dsc_fn *)q->cb;
        const struct ble_gatt_dsc descriptor = { .handle = NOTIFY_SWITCH, .uuid = { .u = { 16 } } };
        if (good) (void)cb(conn, &status, NOTIFY_HANDLE, &descriptor, q->arg);
        (void)cb(conn, good ? &end : &status, NOTIFY_HANDLE, NULL, q->arg);
        break;
    }
    case READ:
    case WRITE: {
        struct ble_gatt_attr attribute = { .handle = q->handle, .om = q->kind == READ && good ? &q->om : NULL };
        (void)((ble_gatt_attr_fn *)q->cb)(conn, &status, &attribute, q->arg);
        break;
    }
    }
}

static void answer(void *arg)
{
    struct question *q = arg;
    if (q->link->open != q || !q->link->up[KVM]) return;
    q->link->open = NULL;
    answer_now(q);
}

static int finger_does(struct question *q);

static int board_does(struct question *q)
{
    if (q->kind == ENCRYPT) q->link->encrypted = true;
    if (q->kind != READ && q->kind != WRITE) return 0;
    const struct ble_gatt_chr_def *part = &w.services[0].characteristics[q->handle - FIRST_HANDLE - 1];
    if ((part->flags & BLE_GATT_CHR_F_WRITE_ENC) != 0 && !q->link->encrypted) return BLE_ATT_ERR_INSUFFICIENT_ENC;
    struct ble_gatt_access_ctxt ctxt = { &q->om };
    return part->access_cb(q->link->conn, q->handle, &ctxt, part->arg);
}

enum { LOST = 1, ANSWER_LOST, SILENT, ANSWER_SILENT, LATE, TOO_LATE, KVM_CUT, KVM_CUT_AFTER, TWICE, BOARD_CUT, BOARD_CUT_AFTER };
static const char *const MESSAGE_FAULTS[] = { /* the last three only with a board */
    "question lost, connection gone", "answer lost, connection gone", "!question lost, then silence for 60 s",
    "!answer lost, then silence for 60 s", "question arrives 3 s late", "answer arrives after the KVM stopped waiting",
    "!power cut of the KVM before", "!power cut of the KVM after",
    "question arrives twice", "!power cut of the board before", "!power cut of the board after",
};

/* The question has reached the board or the finger. */
static void arrives(void *arg)
{
    struct question *q = arg;
    struct link *link = q->link;
    if (!link->finger && (!link->up[BOARD] || host()->stuck)) return;
    const int error = link->finger ? finger_does(q) : board_does(q);
    q->status = error != 0 ? BLE_HS_ERR_ATT_BASE + error : 0;
    switch (q->fault) {
    case ANSWER_LOST: end_link(link, LINK_GONE_MS, LINK_GONE_MS); return;
    case ANSWER_SILENT: silence(); return;
    case KVM_CUT_AFTER: power_cut(KVM, 1000); return;
    case BOARD_CUT_AFTER: power_cut(BOARD, 1000); return;
    }
    (void)later(q->fault == TOO_LATE ? 5020 - WAY_MS : WAY_MS, KVM, answer, q);
}

static void arrives_again(void *arg)
{
    struct question copy = *(struct question *)arg;
    if (copy.link->up[BOARD] && !host()->stuck) (void)board_does(&copy);
}

static int ask(struct question q)
{
    struct link *link = q.link;
    if (link == NULL || !link->up[KVM]) return BLE_HS_ENOTCONN;
    link->open = NULL;
    if (link->dying) { link->open = keep(&q, sizeof(q)); return 0; } /* answered when the KVM notices */
    q.fault = fault(q.name, MESSAGE_FAULTS, link->finger ? KVM_CUT_AFTER : BOARD_CUT_AFTER);
    struct question *mine = link->open = keep(&q, sizeof(q));
    say("KVM: %s", q.name);
    const int there = link->finger ? WORLD : BOARD;
    switch (q.fault) {
    case LOST: end_link(link, LINK_GONE_MS, LINK_GONE_MS); return 0;
    case SILENT: silence(); return 0;
    case KVM_CUT: power_cut(KVM, 1000); return 0;
    case BOARD_CUT: power_cut(BOARD, 1000); return 0;
    case TWICE: (void)later(WAY_MS + 5, BOARD, arrives_again, mine); break;
    }
    (void)later(q.fault == LATE ? 3000 : WAY_MS, there, arrives, mine);
    return 0;
}

int ble_gap_security_initiate(uint16_t conn)
{
    return ask((struct question){ .kind = ENCRYPT, .name = "encrypt", .link = link_of(conn) });
}

int ble_gattc_disc_svc_by_uuid(uint16_t conn, const ble_uuid_t *uuid, ble_gatt_disc_svc_fn *cb, void *arg)
{
    return ask((struct question){ .kind = SERVICE, .name = "find the service", .link = link_of(conn), .uuid = uuid,
                                  .cb = (void (*)(void))cb, .arg = arg });
}

int ble_gattc_disc_all_chrs(uint16_t conn, uint16_t first, uint16_t last, ble_gatt_chr_fn *cb, void *arg)
{
    (void)first; (void)last;
    return ask((struct question){ .kind = PARTS, .name = "find its parts", .link = link_of(conn),
                                  .cb = (void (*)(void))cb, .arg = arg });
}

int ble_gattc_disc_all_dscs(uint16_t conn, uint16_t first, uint16_t last, ble_gatt_dsc_fn *cb, void *arg)
{
    (void)first; (void)last;
    return ask((struct question){ .kind = DESCRIPTORS, .name = "find the switch for notifications", .link = link_of(conn),
                                  .cb = (void (*)(void))cb, .arg = arg });
}

int ble_gattc_read(uint16_t conn, uint16_t handle, ble_gatt_attr_fn *cb, void *arg)
{
    return ask((struct question){ .kind = READ, .name = "read the status", .link = link_of(conn), .handle = handle,
                                  .cb = (void (*)(void))cb, .arg = arg });
}

int ble_gattc_write_flat(uint16_t conn, uint16_t handle, const void *data, uint16_t length, ble_gatt_attr_fn *cb, void *arg)
{
    struct question q = { .kind = WRITE, .link = link_of(conn), .handle = handle, .cb = (void (*)(void))cb, .arg = arg };
    const uint8_t *bytes = data;
    if (os_mbuf_append(&q.om, data, length) != 0) return BLE_HS_EBADDATA;
    if (length == 2 && bytes[0] == 1) q.name = "switch notifications on";
    else if (bytes[0] == 0x57) q.name = bytes[1] == 1 ? "press command" : bytes[1] == 2 ? "ask for the state" : "set the finger";
    else q.name = length == PB_KEY_LEN ? "write the key" : bytes[1] == PB_OP_CHECK ? "prove the key" : "press command";
    return ask(q);
}

/* ---- The SwitchBot finger ---- */

struct note { struct link *link; struct os_mbuf om; uint16_t handle; };
static void note_arrives(void *arg)
{
    struct note *note = arg;
    if (!note->link->up[KVM] || note->link->dying || !host()->running) return;
    struct ble_gap_event event = { .type = BLE_GAP_EVENT_NOTIFY_RX, .notify_rx = {
        .om = &note->om, .attr_handle = note->handle, .conn_handle = note->link->conn } };
    (void)note->link->cb(&event, note->link->arg);
}

static void finger_up(void *arg)
{
    (void)arg;
    sim.pressing = false;
    say("the finger goes up");
}

static void finger_link_lost(void *arg) { end_link(arg, LINK_GONE_MS, LINK_GONE_MS); }

static void finger_lets_go(void *arg)
{
    finger_link_lost(arg);
    sim.press_ms -= w.finger_busy_until - 500 - sim.now;
    sim.press_cut = true;
    finger_up(NULL);
}

static int finger_does(struct question *q)
{
    static const uint8_t OK = 1, FAILED = 2, BUSY = 3, LOW_BATTERY = 6;
    const uint8_t *m = q->om.data;
    if (q->kind != WRITE || q->handle != FIRST_HANDLE + 1 || m[0] != 0x57) return 0;
    const bool press = m[1] == 1, state = m[1] == 2, hold = m[1] == 0x0F;
    static const char *const FAULTS[] = {
        "it is busy", "!it says that its battery is empty", "it says \"failed\" and does nothing",
        "it says \"failed\" and does it", "it does it and says nothing", "it does nothing and says nothing",
        "its answer comes twice", "its answer comes 4 s late", "another part sends \"busy\" first",
        "!connection gone a second later", "its answer comes again 2 s later",
        "it says yes and does nothing", /* not for the press: the KVM could never find out */
        "it does not say how long it holds",
    };
    const int f = fault(press ? "finger is told to press" : state ? "finger is asked for its state" : "finger is told how long",
                        FAULTS, press ? 11 : state ? 13 : 12);
    struct note note = { .link = q->link, .handle = NOTIFY_HANDLE, .om = { .len = 3, .data = { OK, 0xFF, 0 } } };
    if (sim.now < w.finger_busy_until || f == 1) note.om.data[0] = BUSY;
    else if (f == 2) note.om.data[0] = LOW_BATTERY;
    else if (f == 3 || f == 4) note.om.data[0] = FAILED;
    const bool does = note.om.data[0] == OK ? f != 6 && f != 12 : f == 4;
    if (does && state) {
        note.om = (struct os_mbuf){ .len = 13, .data = { OK, 87, 66, 100, 0, 0, 0, 161, 0, 0, (uint8_t)sim.finger_hold } };
        if (f == 13) note.om.len = 10;
    }
    if (does && hold) sim.finger_hold = m[3];
    if (does && press) {
        sim.presses++;
        sim.press_ms = sim.finger_hold * 1000;
        sim.press_cut = false;
        sim.pressing = true;
        say("the finger goes down for %d s", sim.finger_hold);
        w.finger_busy_until = sim.now + sim.press_ms + 500;
        const int gone = sim.finger_hold > 9 ? FAULT("link during a long press", "!gone after 7 s, and the finger lets go",
                                                     "!gone after 9 s, and the finger lets go") : 0;
        if (gone > 0) (void)later(gone == 1 ? 7000 : 9000, WORLD, finger_lets_go, q->link);
        (void)later(sim.press_ms, WORLD, finger_up, NULL);
    }
    if (f == 10) (void)later(1000, WORLD, finger_link_lost, q->link);
    if (f == 5 || f == 6) return 0;
    if (f == 9) {
        const struct note other = { .link = q->link, .handle = 99, .om = { .len = 3, .data = { BUSY, 0xFF, 0 } } };
        (void)later(WAY_MS + 50, KVM, note_arrives, keep(&other, sizeof(other)));
    }
    struct note *mine = keep(&note, sizeof(note));
    (void)later(f == 8 ? 4000 : WAY_MS + 60, KVM, note_arrives, mine);
    if (f == 7 || f == 11) (void)later(WAY_MS + (f == 7 ? 70 : 2060), KVM, note_arrives, mine);
    return 0;
}

/* ---- Advertising and searching ---- */

int ble_gap_adv_active(void) { return w.advertising; }

int ble_gap_adv_set_fields(const struct ble_hs_adv_fields *fields)
{
    w.advert = *fields;
    memcpy(w.advert_data, fields->mfg_data, sizeof(w.advert_data));
    return 0;
}

int ble_gap_adv_stop(void)
{
    if (!w.advert_broken && FAULT("board stops advertising", "!fails until the board restarts")) {
        sim.board_ill = w.advert_broken = true;
    }
    if (w.advert_broken) return BLE_HS_EUNKNOWN;
    if (!w.advertising) return BLE_HS_EALREADY;
    w.advertising = false;
    return 0;
}

int ble_gap_adv_start(uint8_t own, const ble_addr_t *direct, int32_t ms, const struct ble_gap_adv_params *params,
                      ble_gap_event_fn *cb, void *arg)
{
    (void)own; (void)direct; (void)ms; (void)params; (void)arg;
    const int f = w.advert_broken ? 0 : FAULT("board starts advertising", "fails once", "!fails until the board restarts");
    if (f == 2) sim.board_ill = w.advert_broken = true;
    if (f != 0 || w.advert_broken) return BLE_HS_EUNKNOWN;
    if (w.advertising) return BLE_HS_EALREADY;
    w.board_cb = cb;
    w.advertising = true;
    return 0;
}

/* The content of an advertisement goes round as the struct itself. */
int ble_hs_adv_parse_fields(struct ble_hs_adv_fields *out, const uint8_t *data, uint8_t length)
{
    (void)length;
    memcpy(out, data, sizeof(*out));
    return 0;
}

static void heard(const ble_addr_t *address, const struct ble_hs_adv_fields *fields)
{
    const struct gap_call call = { .cb = w.scan->cb, .arg = w.scan->arg, .event = {
        .type = BLE_GAP_EVENT_DISC, .disc = { .addr = *address, .rssi = -60, .data = (const uint8_t *)fields } } };
    (void)later(0, KVM, gap_now, keep(&call, sizeof(call)));
}

static void listen(void *arg)
{
    if (w.scan != arg) return;
    if (sim.now >= w.scan->until) {
        const struct gap_call call = { .cb = w.scan->cb, .arg = w.scan->arg, .event = { .type = BLE_GAP_EVENT_DISC_COMPLETE } };
        w.scan = NULL;
        (void)later(0, KVM, gap_now, keep(&call, sizeof(call)));
        return;
    }
    static const uint8_t FINGER[] = { 0x3D, 0xFD, 'H', 0x40, 87, 0 };
    static struct ble_hs_adv_fields finger = { .svc_data_uuid16 = FINGER, .svc_data_uuid16_len = sizeof(FINGER) };
    if (sim.now >= w.silent_until) {
        if (board_visible()) {
            w.advert.mfg_data = w.advert_data;
            heard(&BOARD_ADDRESS[w.swapped], &w.advert);
        }
        if (sim.finger_there) heard(&FINGER_ADDRESS, &finger);
    }
    (void)later(500, WORLD, listen, arg);
}

int ble_gap_disc(uint8_t own, int32_t ms, const struct ble_gap_disc_params *params, ble_gap_event_fn *cb, void *arg)
{
    (void)own; (void)params;
    const struct scan scan = { cb, arg, sim.now + ms };
    w.scan = keep(&scan, sizeof(scan));
    if (!FAULT("KVM searches", "the search hears nothing and never ends")) (void)later(100, WORLD, listen, w.scan);
    return 0;
}

int ble_gap_disc_active(void) { return w.scan != NULL; }
int ble_gap_disc_cancel(void) { w.scan = NULL; return 0; }

/* ---- Power ---- */

static void start_kvm(void *arg)
{
    (void)arg;
    if (!jetkvm_power_button_init()) broken("the KVM's power button does not start");
}

static void start_board(void *arg)
{
    (void)arg;
    const pb_board_config_t config = { .relay_gpio = 2 };
    if (pb_board_init(&config) != ESP_OK || pb_board_start_ble() != ESP_OK) broken("the board does not start");
}

static void power_on(void *arg)
{
    struct device *device = arg;
    const bool kvm = device == &sim.device[KVM];
    say("%s starts", kvm ? "KVM" : "board");
    if (kvm) { reset_client(); reset_button(); } else reset_board();
    device->on = true;
    device->born = sim.now;
    (void)new_task(kvm ? KVM : BOARD, kvm ? start_kvm : start_board, NULL);
}

static void power_cut(int device, int64_t off_ms)
{
    if (!sim.device[device].on) return;
    say("%s is off", device == KVM ? "KVM" : "board");
    sim.device[device].on = false;
    sim.device[device].life++;
    for (struct fake_task *t = tasks; t < tasks + TASKS; ++t) if (t->device == device) t->alive = false;
    for (int i = 0; i < LINKS; ++i) {
        if (!w.links[i].up[device]) continue;
        w.links[i].up[device] = false;
        if (w.links[i].news != NULL && device == BOARD) call_off(&w.links[i].news);
        end_link(&w.links[i], LINK_GONE_MS, LINK_GONE_MS);
    }
    w.host[device] = (struct host){ 0 };
    w.timers_busy[device] = false;
    if (device == KVM) {
        w.attempt = NULL;
        w.scan = NULL;
    } else {
        w.advertising = w.advert_broken = sim.board_deaf = false;
        if (w.relay_closed) { sim.press_cut = true; relay_opens(); }
    }
    (void)later(off_ms, WORLD, power_on, &sim.device[device]);
    if (running != NULL && running->device == device) leave(); /* and never comes back */
}

void sim_unplug(void)
{
    power_cut(KVM, 1000);
    power_cut(BOARD, 1000);
}

void sim_swap_board(void)
{
    const struct flash next = w.other_board;
    power_cut(BOARD, 1000);
    w.other_board = sim.device[BOARD].flash;
    sim.device[BOARD].flash = next;
    w.swapped = !w.swapped;
    say("%s", w.swapped ? "another board is there instead" : "the first board is there again");
}

void esp_restart(void)
{
    struct device *mine = &sim.device[running->device];
    mine->restarts++;
    say("%s restarts itself", running->device == KVM ? "KVM" : "board");
    if (running->device == BOARD && !sim.board_ill && sim.now - mine->born < DAY_MS) {
        broken("the board restarts for no reason");
    }
    if (running->device == BOARD && w.relay_closed) broken("the board restarts with the relay closed");
    power_cut(running->device, 300);
    abort();
}

void esp_system_abort(const char *why) { say("%s", why); esp_restart(); }

void sim_begin(const struct flash *kvm, const struct flash *board, uint64_t seed)
{
    static bool ready;
    if (!ready) make_stacks();
    ready = true;
    memset(&sim, 0, sizeof(sim));
    memset(&w, 0, sizeof(w));
    for (int i = 0; i < TASKS; ++i) tasks[i].alive = false;
    w.random = seed;
    sim.device[KVM].flash = *kvm;
    sim.device[BOARD].flash = *board;
    power_on(&sim.device[BOARD]);
    power_on(&sim.device[KVM]);
    (void)sim_run(1000, NULL);
    sim.device[BOARD].born -= 5 * 3600 * 1000; /* it has been on for hours */
}
