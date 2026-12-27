/* Cuts the power at every single word that ESP-IDF's NVS writes while the
 * relay board saves presses and new keys, and again while NVS tidies up after
 * that. After each start both records have to be the old or the new one.
 * Exit code: 0 nothing lost, 1 something lost. */
#include <cstdio>
#include <cstring>
#include <ctime>

#include "nvs.h"
#include "nvs_fake.h"
#include "nvs_flash.h"
#include "nvs_partition_manager.hpp"

/* ---- A flash whose power goes after `left` more words ---- */

static const uint32_t SIZE = 0x6000, SECTOR = 4096; /* the size of the board's NVS partition */
typedef struct { uint8_t byte[SIZE]; } flash_t;
static flash_t flash;
static long left = -1, written; /* -1: the power stays on */

static bool power_gone()
{
    if (left == 0) return true;
    if (left > 0) --left;
    ++written;
    return false;
}

const esp_partition_t *esp_partition_find_first(esp_partition_type_t, esp_partition_subtype_t, const char *)
{
    static const esp_partition_t partition = { 0x9000, SIZE, SECTOR, "nvs", false, false };
    return &partition;
}

esp_err_t esp_partition_read_raw(const esp_partition_t *, size_t at, void *data, size_t size)
{
    memcpy(data, flash.byte + at, size);
    return ESP_OK;
}

esp_err_t esp_partition_read(const esp_partition_t *partition, size_t at, void *data, size_t size)
{
    return esp_partition_read_raw(partition, at, data, size);
}

esp_err_t esp_partition_write_raw(const esp_partition_t *, size_t at, const void *data, size_t size)
{
    for (size_t i = 0; i < size; ++i) {
        if (i % 4 == 0 && power_gone()) return ESP_ERR_FLASH_OP_FAIL;
        flash.byte[at + i] &= ((const uint8_t *)data)[i];
    }
    return ESP_OK;
}

esp_err_t esp_partition_write(const esp_partition_t *partition, size_t at, const void *data, size_t size)
{
    return esp_partition_write_raw(partition, at, data, size);
}

esp_err_t esp_partition_erase_range(const esp_partition_t *, size_t at, size_t size)
{
    for (; size > 0; at += SECTOR, size -= SECTOR) {
        if (power_gone()) return ESP_ERR_FLASH_OP_FAIL;
        memset(flash.byte + at, 0xFF, SECTOR);
    }
    return ESP_OK;
}

uint32_t esp_rom_crc32_le(uint32_t crc, const uint8_t *data, uint32_t size)
{
    crc = ~crc;
    while (size-- > 0) {
        crc ^= *data++;
        for (int i = 0; i < 8; ++i) crc = (crc >> 1) ^ (0xEDB88320U & (0U - (crc & 1U)));
    }
    return ~crc;
}

/* NVS wants it, and nobody calls it: encryption is left out here. */
esp_err_t nvs::NVSPartitionManager::secure_init_partition(const char *, nvs_sec_cfg_t *) { return ESP_FAIL; }

/* ---- What the board saves, in the way of pb_board.c ---- */

struct records { struct { uint64_t id; uint8_t state; } last; uint8_t key[16]; };

static esp_err_t save(const char *name, const void *data, size_t size)
{
    nvs_handle_t nvs;
    esp_err_t error = nvs_open("pb", NVS_READWRITE, &nvs);
    if (error != ESP_OK) return error;
    error = nvs_set_blob(nvs, name, data, size);
    if (error == ESP_OK) error = nvs_commit(nvs);
    nvs_close(nvs);
    return error;
}

static bool same(const char *name, const void *a, const void *b, size_t size)
{
    uint8_t now[32];
    size_t length = sizeof(now);
    nvs_handle_t nvs;
    if (nvs_open("pb", NVS_READONLY, &nvs) != ESP_OK) return false;
    const bool found = nvs_get_blob(nvs, name, now, &length) == ESP_OK && length == size;
    nvs_close(nvs);
    return found && (memcmp(now, a, size) == 0 || memcmp(now, b, size) == 0);
}

static long cuts, lost_presses, lost_keys;

/* The board starts again. */
static void check(const records &before, const records &after)
{
    ++cuts;
    left = -1;
    const bool started = nvs_flash_init() == ESP_OK;
    if (!started || !same("last", &before.last, &after.last, sizeof(before.last))) ++lost_presses;
    if (!started || !same("key", before.key, after.key, sizeof(before.key))) ++lost_keys;
    (void)nvs_flash_deinit();
}

/* One start of the board, one record saved; the power goes after `words` words. */
static void start_and_save(const records &r, bool key, long words)
{
    left = words;
    written = 0;
    if (nvs_flash_init() == ESP_OK) (void)(key ? save("key", r.key, sizeof(r.key)) : save("last", &r.last, sizeof(r.last)));
    (void)nvs_flash_deinit();
}

int main()
{
    records now;
    memset(&now, 0, sizeof(now)); /* the gaps too: they are saved as well */
    memset(&flash, 0xFF, sizeof(flash));
    start_and_save(now, false, -1);
    start_and_save(now, true, -1);

    for (int i = 0; i < 400; ++i) { /* enough to fill every page of the partition */
        records next = now;
        const bool key = i % 20 == 19;
        if (key) memset(next.key, i, sizeof(next.key));
        else { next.last.id = 1000U + i / 2; next.last.state = i % 2 == 0 ? 1 : 2; }

        const flash_t before = flash;
        start_and_save(next, key, -1);
        const flash_t after = flash;
        const long words = written;
        for (long word = 0; word < words; ++word) {
            flash = before;
            start_and_save(next, key, word);
            const flash_t broken = flash;
            check(now, next);
            if (word % 7 != 0) continue; /* the second cut only now and then: it takes long */
            flash = broken;
            left = -1;
            written = 0;
            (void)nvs_flash_init();
            (void)nvs_flash_deinit();
            const long repair = written;
            for (long second = 0; second < repair; ++second) {
                flash = broken;
                left = second;
                (void)nvs_flash_init();
                (void)nvs_flash_deinit();
                check(now, next);
            }
        }
        flash = after;
        now = next;
    }
    printf("%ld power cuts, lost press numbers: %ld, lost keys: %ld\n", cuts, lost_presses, lost_keys);
    return lost_presses + lost_keys > 0 ? 1 : 0;
}
