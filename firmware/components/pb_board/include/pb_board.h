/* Relay board: presses the computer's power button for a set time. */
#pragma once
#include <stdbool.h>
#include "esp_err.h"

typedef enum {
    PB_WINDOW_CLOSED, /* two minutes went by without a new KVM */
    PB_WINDOW_OPEN,   /* waiting for a KVM */
    PB_WINDOW_PAIRED, /* a KVM has set and proved a new key */
} pb_window_t;

typedef struct {
    int relay_gpio;
    void (*on_relay)(bool on);           /* simulation hook, may be NULL */
    void (*on_window)(pb_window_t state); /* drives the LED, may be NULL */
} pb_board_config_t;

/* The first thing after boot, before anything else can fail. */
void pb_board_relay_off(int relay_gpio);
esp_err_t pb_board_init(const pb_board_config_t *config);
esp_err_t pb_board_start_ble(void);
/* Somebody held the button on the board: let one KVM set a new key. */
void pb_board_open_window(void);
