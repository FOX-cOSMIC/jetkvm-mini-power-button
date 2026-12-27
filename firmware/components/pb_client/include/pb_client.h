/* Finds, pairs and presses a computer's power button over Bluetooth LE.
 *
 * Nothing stays connected between two taps: each press starts Bluetooth,
 * connects, presses, checks and stops again, with retries until the deadline.
 * One call at a time. */
#pragma once
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include "esp_err.h"
#include "pb_proto.h"

typedef enum {
    PB_TARGET_RELAY = 1,     /* our relay board */
    PB_TARGET_SWITCHBOT = 2, /* SwitchBot Bot finger */
} pb_target_kind_t;

typedef struct {
    pb_target_kind_t kind;
    uint8_t address[6]; /* as printed, most significant byte first */
    uint8_t address_type; /* 0 public, 1 random */
    uint8_t key[PB_KEY_LEN]; /* relay board only */
} pb_target_t;

typedef enum {
    PB_RESULT_DONE = 0,       /* pressed or paired, confirmed by the button device */
    PB_RESULT_NOT_PRESSED,    /* not reached: safe to try again */
    PB_RESULT_UNKNOWN,        /* may have been pressed: look at the computer first */
    PB_RESULT_REFUSED,        /* wrong key, wrong mode or a closed window; trying again will not help */
} pb_result_t;

/* last_error of a finger that refused: its own code, or this one. */
#define PB_BOT_LOW_BATTERY 0x06
#define PB_BOT_PASSWORD 0x07
#define PB_BOT_WRONG_MODE 0xF0

typedef struct {
    pb_result_t result;
    uint8_t connects;   /* connection attempts */
    uint8_t links;      /* connections that came up */
    uint8_t radio_starts; /* 1 when Bluetooth never got stuck */
    uint32_t elapsed_ms;
    int last_error;
    int8_t battery; /* finger: percent, -1 when unknown */
} pb_report_t;

typedef struct {
    esp_err_t (*radio_on)(void);  /* may be NULL */
    void (*radio_off)(void);      /* may be NULL */
} pb_radio_t;

/* Blocks for deadline_ms plus a few seconds. Longer, even for ever, when the
 * radio chip stops answering: the caller needs a limit of its own. */
void pb_client_press(const pb_target_t *target, const pb_command_t *command,
                     const pb_radio_t *radio, uint32_t deadline_ms, pb_report_t *report);

typedef enum {
    PB_FOUND_READY = 0,   /* can be paired now */
    PB_FOUND_HOLD_BUTTON, /* relay board: somebody has to hold its button first */
    PB_FOUND_SWITCH_MODE, /* finger set to on/off: pairing changes that, and its arm may move */
    PB_FOUND_PASSWORD,    /* finger with a password */
} pb_found_state_t;

typedef struct {
    pb_target_kind_t kind;
    uint8_t address[6];
    uint8_t address_type;
    pb_found_state_t state;
    int8_t rssi;    /* dBm */
    int8_t battery; /* percent, -1 when unknown */
} pb_found_t;

/* Reports every button it hears, again and again, until the time is over or
 * *stop is true. on_found runs in the Bluetooth task. False when Bluetooth
 * did not start. */
bool pb_client_search(const pb_radio_t *radio, uint32_t duration_ms, const atomic_bool *stop,
                      void (*on_found)(const pb_found_t *found));

/* Relay board: gives it target->key. Finger: only asks it for its state.
 * Presses nothing. */
void pb_client_pair(const pb_target_t *target, const pb_radio_t *radio,
                    uint32_t deadline_ms, pb_report_t *report);
