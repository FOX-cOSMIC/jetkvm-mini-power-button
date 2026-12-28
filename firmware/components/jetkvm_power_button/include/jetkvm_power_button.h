/* The computer's power button, pressed by a Bluetooth relay board or finger.
 *
 * Functions that return text answer at once: NULL when the work has started
 * in the background, otherwise an error message. */
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define JETKVM_POWER_BUTTON_JSON_MAX 1536

/* Load the saved button; true when this device can drive one. */
bool jetkvm_power_button_init(void);
/* Whether that worked. Without it nothing below may be called. */
bool jetkvm_power_button_available(void);

/* Show or hide the panel. Hiding keeps the button paired: nobody may be there
 * to hold the board's button again. */
const char *jetkvm_power_button_show(bool shown);
bool jetkvm_power_button_shown(void);

/* Listen for buttons for two minutes. */
const char *jetkvm_power_button_search(void);
/* Pair a button from the list by its address. The old one stays in use until
 * the new one has answered. */
const char *jetkvm_power_button_pair(const char *id);
/* "power-short" or "power-long". */
const char *jetkvm_power_button_press(const char *action);
/* The same for a caller that may send its call twice, such as an AI agent:
 * presses only while the number of presses is still the one it has read. A
 * refused call changes nothing. */
const char *jetkvm_power_button_press_once(const char *action, uint32_t presses);

typedef struct {
    bool paired;
    const char *phase; /* as below */
    uint32_t presses;
    char last_press[16]; /* empty while it presses */
    int32_t seconds_ago; /* since last_press; -1: none, or it ended before the KVM started */
    const char *action; /* of the running press or of last_press: "power-short" or "power-long". NULL: no press, or from before the KVM started */
} jetkvm_power_button_state_t;
void jetkvm_power_button_state(jetkvm_power_button_state_t *state);

/* What the panel shows, as JSON:
 * {"phase":"idle|searching|pairing|pressing","presses":0,"lastPress":"...","lastSetup":"...",
 *  "button":{"id","kind","battery"}|null,"found":[{"id","kind","state","rssi","battery"}]}
 * "presses" goes up with every accepted press: as long as it is the same as
 * before a tap, "lastPress" is not about that tap. Both survive a restart, and
 * "lastPress" is gone after ten minutes. */
void jetkvm_power_button_describe(char *json, size_t size);
