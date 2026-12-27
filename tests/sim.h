/* What search.c sees of the simulated devices in sim.c. */
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

enum { KVM, BOARD, WORLD }; /* WORLD: whatever happens outside of both devices */
#define DAY_MS (24 * 3600 * 1000LL) /* the board starts afresh this often */

struct flash { struct { char key[16]; uint8_t data[64]; size_t length; } record[6]; int records; };

struct device {
    bool on;
    int life;     /* counts the starts; what belongs to an earlier life is gone */
    int64_t born; /* when its clock was 0 */
    int restarts; /* how often it has restarted itself */
    struct flash flash;
};

/* Everything about one run. */
extern struct sim {
    int64_t now; /* ms */
    struct device device[2];

    /* the button of the computer */
    int presses;      /* since the owner last set it to 0 */
    int press_ms;     /* length of the last one */
    bool pressing;    /* relay closed, or the finger is down */
    bool press_cut;   /* the last one was cut short: the board lost its power, or the finger its link */
    int finger_hold;  /* seconds the finger will stay down next time */
    bool finger_there;

    bool faulty;      /* things may go wrong now */
    bool grave;       /* something went wrong that may well stop a press */
    bool result_lost; /* the KVM could not save how a press ended, and forgets it with a restart */
    bool hung;        /* something never answered: the KVM may restart itself */
    bool board_ill;   /* something in the board has stopped for good: it may restart itself */
    bool board_deaf;  /* the board's radio chip says yes to everything and does nothing, until the board restarts */
    char wrong[160];  /* the first broken rule; empty: none */
} sim;
extern bool verbose; /* print what happens */

/* seed: for the random numbers. Another one than in the run that filled the
 * flash, or keys and press numbers would come again. */
void sim_begin(const struct flash *kvm, const struct flash *board, uint64_t seed);
/* Lets the devices work until done() says so, for at most ms. True when done. */
bool sim_run(int64_t ms, bool (*done)(void));
/* Runs one function on a device, like a task of its firmware. */
void sim_task(int device, void (*run)(void *), void *arg);
bool board_visible(void);
/* The board tells everybody that a new key is welcome. */
bool board_window_open(void);
/* A stranger connects to the board and stays. NimBLE may report such a connection as failed although it is there. */
void sim_stranger(bool failed);
bool sim_stranger_there(void);
/* Both devices lose their power for a second. */
void sim_unplug(void);
/* Another relay board takes the place of this one, and with the next call this one is back. */
void sim_swap_board(void);
/* The board still counts a connection that ended more than `ms` ago. */
bool board_has_dead_link(int64_t ms);
void say(const char *format, ...) __attribute__((format(printf, 1, 2)));
void broken(const char *format, ...) __attribute__((format(printf, 1, 2)));

/* search.c: every place where something can go wrong asks this. 0: all is
 * well, else the number of the fault that happens now. A name with "!" in
 * front is a grave fault. */
int fault(const char *where, const char *const *names, int count);
#define FAULT(where, ...) fault(where, (const char *const[]){ __VA_ARGS__ }, \
                                sizeof((const char *const[]){ __VA_ARGS__ }) / sizeof(char *))
