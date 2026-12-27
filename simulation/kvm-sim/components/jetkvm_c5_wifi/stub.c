#include "jetkvm_c5_wifi.h"

#include <stdbool.h>
#include <stdio.h>

/* Stands in for the radio chip's switch. Like the real one it knows whether
 * somebody has Bluetooth, and refuses it to a second one. The console can make
 * it fail, and the tests take the radio off the air when it is switched off. */
int jetkvm_c5_wifi_failures;
static bool s_taken;

esp_err_t jetkvm_c5_wifi_bt_acquire(void)
{
    if (s_taken) return ESP_ERR_INVALID_STATE;
    if (jetkvm_c5_wifi_failures > 0) {
        jetkvm_c5_wifi_failures--;
        return ESP_ERR_INVALID_STATE;
    }
    s_taken = true;
    return ESP_OK;
}

void jetkvm_c5_wifi_bt_release(void)
{
    printf(s_taken ? "@RADIO 0\n" : "@WRONG: Bluetooth was given back twice\n");
    s_taken = false;
}
