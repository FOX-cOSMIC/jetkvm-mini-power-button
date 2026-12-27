/* Stands in for the Mini: runs the same power button code as the real firmware.
 * Console: SEARCH, PAIR <address>, PRESS <power-short|power-long>, VIEW,
 * RADIO <how often switching Bluetooth on fails from now on>,
 * MEMORY <KB that are left free from now on, 0: all of it>,
 * WIFI (ESP-IDF's own Wi-Fi setup over Bluetooth, for two seconds). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "driver/uart.h"
#include "driver/uart_vfs.h"
#include "esp_event.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_system.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "jetkvm_c5_wifi.h"
#include "jetkvm_power_button.h"
#include "nvs_flash.h"
#include "protocomm.h"
#include "protocomm_ble.h"

/* Stops when the emulator's clock tick stops; the tests look for that. */
static void beat_task(void *arg)
{
    (void)arg;
    for (;;) {
        printf("@BEAT\n");
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}

static void leave_memory(size_t left)
{
    static void *taken[32];
    static int count;
    while (count > 0) free(taken[--count]);
    while (left > 0 && count < 32 && esp_get_free_heap_size() > left + 1024) {
        const size_t over = esp_get_free_heap_size() - left;
        const size_t block = heap_caps_get_largest_free_block(MALLOC_CAP_DEFAULT);
        taken[count] = malloc(block < over ? block : over);
        if (taken[count] == NULL) break;
        count++;
    }
    printf("@HEAP %u\n", (unsigned)esp_get_free_heap_size());
}

/* The Mini does this when it finds no known Wi-Fi. It uses the same Bluetooth
 * program as the power button and leaves its own settings behind. */
static const char *wifi_setup(void)
{
    static protocomm_ble_name_uuid_t names[] = { { "prov-config", 0xFF52 } };
    protocomm_ble_config_t config = {
        .device_name = "JetKVM", .service_uuid = { 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16 },
        .nu_lookup_count = 1, .nu_lookup = names,
    };
    if (jetkvm_c5_wifi_bt_acquire() != ESP_OK) return "Bluetooth is taken";
    protocomm_t *setup = protocomm_new();
    if (setup == NULL || protocomm_ble_start(setup, &config) != ESP_OK) return "Setup failed";
    vTaskDelay(pdMS_TO_TICKS(2000));
    const esp_err_t error = protocomm_ble_stop(setup);
    protocomm_delete(setup);
    jetkvm_c5_wifi_bt_release();
    return error == ESP_OK ? NULL : "Setup did not stop";
}

void app_main(void)
{
    ESP_ERROR_CHECK(nvs_flash_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    ESP_ERROR_CHECK(uart_driver_install(UART_NUM_0, 512, 0, 0, NULL, 0));
    uart_vfs_dev_use_driver(UART_NUM_0);
    ESP_ERROR_CHECK(jetkvm_power_button_init() ? ESP_OK : ESP_FAIL);
    printf("@READY\n");
    (void)xTaskCreate(beat_task, "beat", 2560, NULL, 1, NULL);
    static char json[JETKVM_POWER_BUTTON_JSON_MAX];
    char line[128];
    for (;;) {
        if (fgets(line, sizeof(line), stdin) == NULL) continue;
        line[strcspn(line, "\r\n")] = '\0';
        char *value = strchr(line, ' ');
        if (value != NULL) *value++ = '\0';
        if (strcmp(line, "VIEW") == 0) {
            jetkvm_power_button_describe(json, sizeof(json));
            printf("@VIEW %s\n@HEAP %u\n", json, (unsigned)esp_get_free_heap_size());
            continue;
        }
        const char *error = "?";
        if (strcmp(line, "RADIO") == 0) {
            extern int jetkvm_c5_wifi_failures;
            jetkvm_c5_wifi_failures = value != NULL ? atoi(value) : 0;
            error = NULL;
        }
        if (strcmp(line, "MEMORY") == 0) {
            leave_memory(value != NULL ? atoi(value) * 1024U : 0);
            error = NULL;
        }
        if (strcmp(line, "WIFI") == 0) error = wifi_setup();
        else if (strcmp(line, "SEARCH") == 0) error = jetkvm_power_button_search();
        else if (strcmp(line, "PAIR") == 0) error = jetkvm_power_button_pair(value != NULL ? value : "");
        else if (strcmp(line, "PRESS") == 0) error = jetkvm_power_button_press(value != NULL ? value : "");
        printf("@ANSWER %s\n", error != NULL ? error : "ok");
    }
}
