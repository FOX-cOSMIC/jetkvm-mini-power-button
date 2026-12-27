#include "pb_proto.h"

#include <string.h>

#include "psa/crypto.h"

#define SIGNED_LEN 12
#define TAG_LEN 8

static void put64(uint8_t *out, uint64_t value)
{
    for (int i = 0; i < 8; ++i) out[i] = (uint8_t)(value >> (8 * i));
}

static uint64_t get64(const uint8_t *in)
{
    uint64_t value = 0;
    for (int i = 7; i >= 0; --i) value = (value << 8) | in[i];
    return value;
}

static bool sign(const uint8_t message[SIGNED_LEN], uint64_t nonce,
                 const uint8_t key[PB_KEY_LEN], uint8_t tag[TAG_LEN])
{
    uint8_t input[3 + 8 + SIGNED_LEN] = { 'P', 'B', '1' };
    uint8_t mac[32];
    size_t mac_length = 0;
    put64(input + 3, nonce);
    memcpy(input + 11, message, SIGNED_LEN);

    if (psa_crypto_init() != PSA_SUCCESS) return false;
    psa_key_attributes_t attributes = PSA_KEY_ATTRIBUTES_INIT;
    psa_set_key_type(&attributes, PSA_KEY_TYPE_HMAC);
    psa_set_key_usage_flags(&attributes, PSA_KEY_USAGE_SIGN_MESSAGE);
    psa_set_key_algorithm(&attributes, PSA_ALG_HMAC(PSA_ALG_SHA_256));
    psa_key_id_t id = 0;
    if (psa_import_key(&attributes, key, PB_KEY_LEN, &id) != PSA_SUCCESS) return false;
    psa_status_t status = psa_mac_compute(id, PSA_ALG_HMAC(PSA_ALG_SHA_256), input,
                                          sizeof(input), mac, sizeof(mac), &mac_length);
    (void)psa_destroy_key(id);
    if (status != PSA_SUCCESS) return false;
    memcpy(tag, mac, TAG_LEN);
    return true;
}

bool pb_command_encode(const pb_command_t *command, uint64_t nonce,
                       const uint8_t key[PB_KEY_LEN], uint8_t out[PB_MSG_LEN])
{
    out[0] = PB_VERSION;
    out[1] = command->op;
    out[2] = (uint8_t)command->hold_ms;
    out[3] = (uint8_t)(command->hold_ms >> 8);
    put64(out + 4, command->id);
    return sign(out, nonce, key, out + SIGNED_LEN);
}

bool pb_command_decode(const uint8_t *message, int length, uint64_t nonce,
                       const uint8_t key[PB_KEY_LEN], pb_command_t *out)
{
    uint8_t tag[TAG_LEN];
    if (length != PB_MSG_LEN || message[0] != PB_VERSION) return false;
    if (!sign(message, nonce, key, tag)) return false;
    uint8_t difference = 0;
    for (int i = 0; i < TAG_LEN; ++i) difference |= tag[i] ^ message[SIGNED_LEN + i];
    if (difference != 0) return false;
    out->op = message[1];
    out->hold_ms = (uint16_t)(message[2] | (message[3] << 8));
    out->id = get64(message + 4);
    return out->id != 0;
}

void pb_status_encode(const pb_status_t *status, uint8_t out[PB_MSG_LEN])
{
    out[0] = PB_VERSION;
    out[1] = status->state;
    put64(out + 2, status->nonce);
    put64(out + 10, status->last_id);
    out[18] = status->relay_on;
    out[19] = status->presses;
}

bool pb_status_decode(const uint8_t *message, int length, pb_status_t *out)
{
    if (length != PB_MSG_LEN || message[0] != PB_VERSION) return false;
    out->state = message[1];
    out->nonce = get64(message + 2);
    out->last_id = get64(message + 10);
    out->relay_on = message[18] != 0;
    out->presses = message[19];
    return true;
}

void pb_adv_encode(uint8_t flags, uint8_t out[PB_ADV_LEN])
{
    const uint8_t data[PB_ADV_LEN] = { 0xFF, 0xFF, 'P', 'B', flags };
    memcpy(out, data, PB_ADV_LEN);
}

bool pb_adv_decode(const uint8_t *data, int length, uint8_t *flags)
{
    if (data == NULL || length != PB_ADV_LEN) return false;
    if (data[0] != 0xFF || data[1] != 0xFF || data[2] != 'P' || data[3] != 'B') return false;
    *flags = data[4];
    return true;
}
