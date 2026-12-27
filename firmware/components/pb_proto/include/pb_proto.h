/* Power button protocol, shared by the relay board and the KVM.
 *
 * One user tap = one random 64-bit id. The KVM may repeat a command as often
 * as it likes; the board presses at most once per id. Every message fits the
 * default 20-byte BLE payload, so no MTU exchange is needed. */
#pragma once
#include <stdbool.h>
#include <stdint.h>

#define PB_MSG_LEN 20
#define PB_KEY_LEN 16
#define PB_VERSION 1

typedef enum {
    PB_OP_SHORT = 1,
    PB_OP_LONG = 2,
    PB_OP_CHECK = 3, /* proves the key and never presses; the first one after pairing makes a new key valid */
} pb_op_t;

typedef enum {
    PB_STATE_IDLE = 0,        /* never pressed */
    PB_STATE_PRESSING = 1,
    PB_STATE_DONE = 2,        /* last_id was pressed and released */
    PB_STATE_INTERRUPTED = 3, /* the board lost power while it pressed last_id */
} pb_state_t;

/* ATT application errors the board answers a command with. */
#define PB_ATT_ERR_AUTH 0x80
#define PB_ATT_ERR_BUSY 0x81
#define PB_ATT_ERR_BAD  0x82
#define PB_ATT_ERR_CLOSED 0x83 /* a new key, but nobody held the board's button */

/* Manufacturer data in the board's advertisement: company 0xFFFF, "PB", flags. */
#define PB_ADV_LEN 5
#define PB_ADV_OPEN   0x01 /* the button was held: a new key is welcome */
#define PB_ADV_PAIRED 0x02 /* the board has a key */

typedef struct {
    uint8_t op;
    uint16_t hold_ms;
    uint64_t id;
} pb_command_t;

typedef struct {
    uint8_t state;
    uint64_t nonce; /* new for every connection and after every accepted press */
    uint64_t last_id;
    bool relay_on;
    uint8_t presses; /* since the board started, wraps */
} pb_status_t;

bool pb_command_encode(const pb_command_t *command, uint64_t nonce,
                       const uint8_t key[PB_KEY_LEN], uint8_t out[PB_MSG_LEN]);
/* False when the length, version, content or signature is wrong. */
bool pb_command_decode(const uint8_t *message, int length, uint64_t nonce,
                       const uint8_t key[PB_KEY_LEN], pb_command_t *out);
void pb_status_encode(const pb_status_t *status, uint8_t out[PB_MSG_LEN]);
bool pb_status_decode(const uint8_t *message, int length, pb_status_t *out);
void pb_adv_encode(uint8_t flags, uint8_t out[PB_ADV_LEN]);
bool pb_adv_decode(const uint8_t *data, int length, uint8_t *flags);

/* 7a5b0001-6c1e-4f0a-9d5e-2f6b1c0d3e4f and ...0002 to ...0004 */
#define PB_UUID128(n) \
    BLE_UUID128_INIT(0x4f, 0x3e, 0x0d, 0x1c, 0x6b, 0x2f, 0x5e, 0x9d, \
                     0x0a, 0x4f, 0x1e, 0x6c, (n), 0x00, 0x5b, 0x7a)
#define PB_UUID_SERVICE PB_UUID128(0x01)
#define PB_UUID_COMMAND PB_UUID128(0x02)
#define PB_UUID_STATUS  PB_UUID128(0x03)
#define PB_UUID_KEY     PB_UUID128(0x04) /* write a new key, encrypted links only */
