/* The emulated chip has no C5 radio to switch on. */
#pragma once
#include "esp_err.h"
esp_err_t jetkvm_c5_wifi_bt_acquire(void);
void jetkvm_c5_wifi_bt_release(void);
