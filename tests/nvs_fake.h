/* What ESP-IDF's NVS needs, for this computer. run.sh puts this file in place
 * of the headers that are not NVS's own. */
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef int esp_err_t;
typedef struct esp_blockdev *esp_blockdev_handle_t;
enum { ESP_OK = 0, ESP_FAIL = -1, ESP_ERR_NO_MEM = 0x101, ESP_ERR_INVALID_ARG, ESP_ERR_INVALID_STATE, ESP_ERR_INVALID_SIZE,
       ESP_ERR_NOT_FOUND, ESP_ERR_NOT_SUPPORTED, ESP_ERR_NOT_ALLOWED = 0x10D, ESP_ERR_FLASH_OP_FAIL = 0x6001 };
#define ESP_ERROR_CHECK(x) do { if ((x) != ESP_OK) { printf("error in line %d\n", __LINE__); abort(); } } while (0)
#define IRAM_ATTR
#define IDF_DEPRECATED(text)
#define ESP_LOGE(tag, ...) ((void)(tag))
#define ESP_LOGW(tag, ...) ((void)(tag))
#define ESP_LOGI(tag, ...) ((void)(tag))
#define ESP_LOGD(tag, ...) ((void)(tag))
#define ESP_LOGV(tag, ...) ((void)(tag))
#define MALLOC_CAP_SPIRAM 0
#define MALLOC_CAP_DEFAULT 0
#define heap_caps_malloc(size, caps) malloc(size)
#define heap_caps_calloc(count, size, caps) calloc(count, size)
#define heap_caps_free(memory) free(memory)

typedef enum { ESP_PARTITION_TYPE_APP, ESP_PARTITION_TYPE_DATA } esp_partition_type_t;
typedef enum { ESP_PARTITION_SUBTYPE_DATA_NVS = 2, ESP_PARTITION_SUBTYPE_DATA_NVS_KEYS = 4 } esp_partition_subtype_t;
typedef struct { uint32_t address, size, erase_size; char label[17]; bool encrypted, readonly; } esp_partition_t;
#ifdef __cplusplus
extern "C" {
#endif
const esp_partition_t *esp_partition_find_first(esp_partition_type_t type, esp_partition_subtype_t subtype, const char *label);
esp_err_t esp_partition_read_raw(const esp_partition_t *partition, size_t at, void *data, size_t size);
esp_err_t esp_partition_read(const esp_partition_t *partition, size_t at, void *data, size_t size);
esp_err_t esp_partition_write_raw(const esp_partition_t *partition, size_t at, const void *data, size_t size);
esp_err_t esp_partition_write(const esp_partition_t *partition, size_t at, const void *data, size_t size);
esp_err_t esp_partition_erase_range(const esp_partition_t *partition, size_t at, size_t size);
uint32_t esp_rom_crc32_le(uint32_t crc, const uint8_t *data, uint32_t size);
#ifdef __cplusplus
}
#endif
