#include <stdio.h>
#include <string.h>

#include "driver/gpio.h"
#include "driver/uart.h"
#include "driver/uart_vfs.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs_flash.h"
#include "pb_board.h"
#include "sdkconfig.h"

static const char *TAG = "main";

/* ---- The button and the light on the board ---- */

#define HOLD_MS 3000
#define TICK_MS 50
static volatile pb_window_t s_window = PB_WINDOW_CLOSED;
static volatile int s_window_age_ms;

static bool button_down(void);
static void light(bool on);

static void window_changed(pb_window_t state)
{
    s_window = state;
    s_window_age_ms = 0;
    printf("@WINDOW %d\n", state); /* the tests look for that */
    fflush(stdout);
}

/* Blinks while the board waits for a KVM, then stays on for five seconds
 * once it is paired. */
static void controls_task(void *arg)
{
    (void)arg;
    int held_ms = 0;
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(TICK_MS));
        if (s_window_age_ms < 1000000) s_window_age_ms += TICK_MS;
        held_ms = button_down() ? held_ms + TICK_MS : 0;
        if (held_ms == HOLD_MS) pb_board_open_window();
        light((s_window == PB_WINDOW_OPEN && (s_window_age_ms / 250) % 2 == 0) ||
              (s_window == PB_WINDOW_PAIRED && s_window_age_ms < 5000));
    }
}

#if CONFIG_PB_SIMULATION
static volatile bool s_down;

static bool button_down(void) { return s_down; }

static void light(bool on)
{
    static bool was_on;
    if (on == was_on) return;
    was_on = on;
    printf("@LIGHT %d\n", on);
    fflush(stdout);
}

/* The console moves the button: DOWN and UP. */
static void finger_task(void *arg)
{
    (void)arg;
    char line[32];
    for (;;) {
        if (fgets(line, sizeof(line), stdin) == NULL) vTaskDelay(pdMS_TO_TICKS(20));
        else if (strncmp(line, "DOWN", 4) == 0) s_down = true;
        else if (strncmp(line, "UP", 2) == 0) s_down = false;
    }
}

/* Stops when the emulator's clock tick stops; the tests look for that. */
static void beat_task(void *arg)
{
    (void)arg;
    for (;;) {
        printf("@BEAT\n");
        fflush(stdout);
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}

static void pins_start(void)
{
    (void)xTaskCreate(beat_task, "beat", 2560, NULL, 1, NULL);
    ESP_ERROR_CHECK(uart_driver_install(UART_NUM_0, 512, 0, 0, NULL, 0));
    uart_vfs_dev_use_driver(UART_NUM_0);
    ESP_ERROR_CHECK(xTaskCreate(finger_task, "finger", 4096, NULL, 4, NULL) == pdPASS ? ESP_OK : ESP_FAIL);
}

static void print_relay(bool on)
{
    printf("@RELAY %d %lld\n", on, (long long)(esp_timer_get_time() / 1000));
    fflush(stdout);
}
#else
#define print_relay NULL

static bool button_down(void) { return gpio_get_level(CONFIG_PB_BUTTON_GPIO) == 0; }
static void light(bool on) { (void)gpio_set_level(CONFIG_PB_LED_GPIO, on); }

static void pins_start(void)
{
    const gpio_config_t button = {
        .pin_bit_mask = 1ULL << CONFIG_PB_BUTTON_GPIO, .mode = GPIO_MODE_INPUT, .pull_up_en = GPIO_PULLUP_ENABLE,
    };
    const gpio_config_t led = { .pin_bit_mask = 1ULL << CONFIG_PB_LED_GPIO, .mode = GPIO_MODE_OUTPUT };
    ESP_ERROR_CHECK(gpio_config(&button));
    ESP_ERROR_CHECK(gpio_config(&led));
}
#endif

void app_main(void)
{
    pb_board_relay_off(CONFIG_PB_RELAY_GPIO);
    esp_err_t error = nvs_flash_init();
    if (error == ESP_ERR_NVS_NO_FREE_PAGES || error == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ESP_ERROR_CHECK(nvs_flash_init());
    }
    const pb_board_config_t config = {
        .relay_gpio = CONFIG_PB_RELAY_GPIO,
        .on_relay = print_relay,
        .on_window = window_changed,
    };
    ESP_ERROR_CHECK(pb_board_init(&config));
    ESP_ERROR_CHECK(pb_board_start_ble());
    pins_start();
    ESP_ERROR_CHECK(xTaskCreate(controls_task, "controls", 3072, NULL, 4, NULL) == pdPASS ? ESP_OK : ESP_FAIL);
    ESP_LOGI(TAG, "@READY");
}
