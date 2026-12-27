/* One file of the firmware as it is, and a function that sets its variables
 * back to what they are after a restart. build.sh makes the list of them:
 * every name in the file that starts with s_. */
#include FIRMWARE_FILE

static const struct { void *at; size_t size; } VARIABLES[] = {
#include VARIABLE_LIST
};

void RESET(void)
{
    static uint8_t fresh[8192]; /* as the program started */
    static bool known;
    uint8_t *at = fresh;
    for (size_t i = 0; i < sizeof(VARIABLES) / sizeof(VARIABLES[0]); ++i) {
        const size_t size = VARIABLES[i].size;
        if (at + size > fresh + sizeof(fresh)) abort();
        if (!known) memcpy(at, VARIABLES[i].at, size);
        /* constants never differ, and must not be written */
        else if (memcmp(VARIABLES[i].at, at, size) != 0) memcpy(VARIABLES[i].at, at, size);
        at += size;
    }
    known = true;
}
