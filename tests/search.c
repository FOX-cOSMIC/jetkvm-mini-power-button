/* The owner in front of the panel. He pairs and presses while up to N things
 * go wrong, in every combination, and compares what the panel says with what
 * the button did.
 *
 * usage: search list | <number of faults> [scenario] | mistake
 *   list     the names of the scenarios
 *   mistake  up to 2 faults, stops at the first broken rule; for mistakes.py */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "jetkvm_power_button.h"
#include "pb_board.h"
#include "sim.h"

#ifndef FORCE_MS
#define FORCE_MS 11000
#endif
#define RELAY_ID "B0:00:00:00:00:01"
#define OTHER_ID "B0:00:00:00:00:03" /* a second relay board */
#define FINGER_ID "F0:00:00:00:00:02"
#define PATIENCE_MS 480000 /* a KVM that hangs restarts after 5 minutes */
#define CALM_MS 150000     /* the board repairs itself in less */
#define WINDOW_MS 120000   /* a board takes a new key for this long after its button was held */
#define KEPT_MS 600000     /* the panel shows a result for this long */

/* ---- Faults: the steps of one run, and which of them go wrong ---- */

#define MAX_FAULTS 3
#define MAX_STEPS 4000
struct plan { int count; struct { int step, kind; } fault[MAX_FAULTS]; };
static struct plan plan;
static int steps;
static uint8_t kinds[MAX_STEPS]; /* how many ways to go wrong each step has */

int fault(const char *where, const char *const *names, int count)
{
    if (!sim.faulty) return 0;
    const int step = steps++;
    if (step >= MAX_STEPS) { fprintf(stderr, "too many steps\n"); abort(); }
    kinds[step] = (uint8_t)count;
    for (int i = 0; i < plan.count; ++i) {
        if (plan.fault[i].step != step) continue;
        const char *name = names[plan.fault[i].kind - 1];
        const bool grave = name[0] == '!';
        if (grave) sim.grave = true;
        say("*** FAULT at \"%s\": %s", where, name + grave);
        return plan.fault[i].kind;
    }
    return 0;
}

/* ---- What the owner sees and does ---- */

static char panel[JETKVM_POWER_BUTTON_JSON_MAX];

struct call { const char *(*run)(const char *); const char *arg, *error; bool over; };
static struct call call;
static struct { const char *action; int life; } accepted; /* the last press that the KVM has accepted */

static void call_task(void *arg)
{
    (void)arg;
    call.error = call.run(call.arg);
    if (call.error == NULL && call.arg != NULL && strncmp(call.arg, "power-", 6) == 0) {
        accepted.action = call.arg;
        accepted.life = sim.device[KVM].life;
    }
    call.over = true;
}

static int kvm_life;
static bool call_over(void) { return call.over || sim.device[KVM].life != kvm_life; }
static bool kvm_on(void) { return sim.device[KVM].on; }
static bool board_on(void) { return sim.device[BOARD].on; }

/* The web page asks the KVM. NULL: accepted, or the KVM went down. */
static const char *ask_kvm(const char *(*run)(const char *), const char *arg)
{
    (void)sim_run(PATIENCE_MS, kvm_on);
    kvm_life = sim.device[KVM].life;
    call = (struct call){ .run = run, .arg = arg };
    sim_task(KVM, call_task, NULL);
    if (!sim_run(PATIENCE_MS, call_over)) broken("the KVM does not answer the web page");
    return call.error;
}

/* An agent has no clock: what the KVM says about the time since the last press
 * has to be right, or that it does not know. Compared at every look with what
 * the looks before have seen. */
static struct { uint32_t presses; int life; int64_t at, from, to; } clock_seen; /* the press ended between from and to; to 0: nobody saw it */
static void check_seconds(void)
{
    jetkvm_power_button_state_t state;
    jetkvm_power_button_state(&state);
    const int life = sim.device[KVM].life;
    const bool result = strcmp(state.phase, "idle") == 0 && state.last_press[0] != '\0';
    const bool restarted = life != clock_seen.life, counted = state.presses != clock_seen.presses;
    if (!result && state.seconds_ago != -1) broken("%d seconds since a press without a result", (int)state.seconds_ago);
    if (strcmp(state.phase, "pressing") == 0) {
        clock_seen.to = 0;
        clock_seen.from = sim.now;
    } else if (result && restarted && !counted) {
        clock_seen.to = clock_seen.from = -1; /* from before the restart */
    } else if (result && !restarted && (counted || clock_seen.to == 0)) {
        clock_seen.from = counted ? clock_seen.at : clock_seen.from;
        clock_seen.to = sim.now;
    } else if (restarted) {
        clock_seen.to = -2; /* pressed and started again since the last look: either can be right */
    }
    if (result && clock_seen.to == -1 && state.seconds_ago != -1) broken("%d seconds since a press before a restart", (int)state.seconds_ago);
    if (result && clock_seen.to > 0 && (state.seconds_ago < 0 || state.seconds_ago * 1000LL > sim.now - clock_seen.from + 1000 ||
                                        state.seconds_ago * 1000LL < sim.now - clock_seen.to - 1000)) {
        broken("%d seconds since a press that ended %d to %d seconds ago", (int)state.seconds_ago,
               (int)((sim.now - clock_seen.to) / 1000), (int)((sim.now - clock_seen.from) / 1000));
    }
    clock_seen.presses = state.presses;
    clock_seen.life = life;
    clock_seen.at = sim.now;
}

/* The same for the action of that press. */
static void check_action(void)
{
    jetkvm_power_button_state_t state;
    jetkvm_power_button_state(&state);
    const bool press = strcmp(state.phase, "pressing") == 0 || state.last_press[0] != '\0';
    const char *right = press && accepted.life == sim.device[KVM].life ? accepted.action : NULL;
    if (right == NULL ? state.action != NULL : state.action == NULL || strcmp(state.action, right) != 0) {
        broken("the last press was %s, but the KVM says %s", right ? right : "not known", state.action ? state.action : "nothing");
    }
}

static const char *describe(const char *unused)
{
    (void)unused;
    jetkvm_power_button_describe(panel, sizeof(panel));
    check_seconds();
    check_action();
    return NULL;
}
static void look(void) { do (void)ask_kvm(describe, NULL); while (!call.over && sim.wrong[0] == '\0'); }

static bool wait_for(const char *words, int64_t ms)
{
    for (const int64_t end = sim.now + ms; sim.now < end; (void)sim_run(500, NULL)) {
        look();
        if (strstr(panel, words) != NULL) return true;
        if (sim.wrong[0] != '\0') return false;
    }
    return false;
}

/* The text behind a name in what the panel shows. */
static const char *shown(const char *name)
{
    static char text[32];
    char format[40];
    text[0] = '\0';
    look();
    (void)snprintf(format, sizeof(format), "\"%s\":\"", name);
    const char *at = strstr(panel, format);
    if (at != NULL) (void)sscanf(at + strlen(format), "%31[^\"]", text);
    return text;
}

static bool list_empty(void) { look(); return strstr(panel, "\"found\":[]") != NULL; }

static bool has_button(const char *id)
{
    char words[60];
    look();
    (void)snprintf(words, sizeof(words), "\"button\":{\"id\":\"%s\"", id);
    return strstr(panel, words) != NULL;
}

/* ---- One tap ---- */

/* Changes with every tap that the KVM has accepted. */
static int tap_number(void)
{
    look();
    const char *at = strstr(panel, "\"presses\":");
    return at != NULL ? atoi(at + strlen("\"presses\":")) : -1;
}

static bool finger;       /* what is paired */
static int wanted_ms;
static char answer[32];   /* to the last tap */

static bool is(const char *text) { return strcmp(answer, text) == 0; }

/* Is the answer to the last tap (still) true? */
static void judge(void)
{
    const int n = sim.presses;
    if (n > 1) broken("one tap, %d presses", n);
    if (is("pressed") && (n != 1 || sim.pressing || sim.press_ms != wanted_ms)) broken("says pressed, but it was not");
    /* every other word says that nothing happened, and why; no word at all is
     * no better, but a KVM that could not save the result may have none left */
    const bool forgotten = sim.result_lost && (is("") || is("not-accepted"));
    if (n > 0 && !is("pressed") && !is("unclear") && !forgotten) broken("says \"%s\", but it was pressed", answer);
    if (n > 0 && !sim.pressing) {
        /* only a power cut makes a press shorter; longer it can only be until the guard timer ends it */
        const int extra = sim.press_ms - wanted_ms;
        if (extra > 300) broken("the relay stays closed too long: %d ms", sim.press_ms);
        if (extra < 0 ? !sim.press_cut : extra > 0 && !sim.board_ill) broken("wrong length of the press: %d ms", sim.press_ms);
    }
}

static void tap(const char *action)
{
    finger = has_button(FINGER_ID);
    wanted_ms = strcmp(action, "power-long") == 0 ? FORCE_MS : finger ? 0 : 500;
    sim.presses = 0;
    sim.result_lost = false;
    answer[0] = '\0';
    const int before = tap_number(), board = sim.device[BOARD].life;
    say("the owner taps %s", action);
    const char *error = ask_kvm(jetkvm_power_button_press, action);
    const int life = kvm_life;
    if (error != NULL) {
        if (!sim.grave) broken("the KVM does not accept a tap: %s", error);
        (void)snprintf(answer, sizeof(answer), "not-accepted");
        judge();
        return;
    }
    if (!wait_for("\"phase\":\"idle\"", PATIENCE_MS)) broken("the KVM stays busy with a press");
    if (!list_empty()) broken("a wrong tap in the old list could replace the button");
    const bool accepted = tap_number() > before; /* the page's own rule: else the result is that of an earlier tap */
    (void)snprintf(answer, sizeof(answer), "%s", accepted ? shown("lastPress") : "not-accepted");
    say("the panel says \"%s\"", answer);
    if (life == sim.device[KVM].life && (is("") || is("not-accepted"))) broken("a tap without an answer");
    if (is("refused") && !finger) broken("the board refuses its own KVM");
    /* a board that has started afresh in between may have lost how the press ended */
    if (!finger && !sim.grave && !is("pressed") && board == sim.device[BOARD].life) {
        broken("no serious fault, but the press fails: %s", answer);
    }
    if (!finger && plan.count == 1 && sim.result_lost && !is("pressed")) broken("a flash that takes nothing keeps the owner from his button");
    judge();
}

/* ---- Pairing ---- */

static const char *find(const char *unused) { (void)unused; return jetkvm_power_button_search(); }
static void open_window(void *arg) { (void)arg; pb_board_open_window(); }

/* True as soon as the list has the button in this state; false when the search is over. */
static bool listed(const char *id, const char *state)
{
    char words[80];
    (void)snprintf(words, sizeof(words), "\"id\":\"%s\",\"kind\":\"%s\",\"state\":\"%s", id,
                   strcmp(id, FINGER_ID) == 0 ? "switchbot" : "relay", state);
    for (const int64_t end = sim.now + PATIENCE_MS; sim.now < end; (void)sim_run(500, NULL)) {
        look();
        if (strstr(panel, words) != NULL) return true;
        if (strstr(panel, "\"phase\":\"idle\"") != NULL) return false;
    }
    broken("the KVM stays busy with a search");
    return false;
}

static int hesitation_ms; /* from the held button to the tap in the list */

/* Finds and pairs a button; returns what the panel says about it. The other
 * board without a held button: its window has closed just before the tap. */
static const char *pair(const char *id, bool hold)
{
    const char *result = "";
    const bool welcome = hold || strcmp(id, OTHER_ID) != 0;
    int board = 0;
    int64_t held_at = 0;
    sim.presses = 0;
    /* once more when Bluetooth did not start or the KVM restarted before the owner could choose */
    for (int tries = 0; tries <= MAX_FAULTS && (result[0] == '\0' || strcmp(result, "no-bluetooth") == 0); ++tries) {
        say("the owner searches");
        const char *error = ask_kvm(find, NULL);
        if (error != NULL) broken("the KVM does not search: %s", error);
        if (hold) {
            (void)sim_run(3000, NULL);
            (void)sim_run(PATIENCE_MS, board_on);
            say("the owner holds the button on the board");
            board = sim.device[BOARD].life;
            held_at = sim.now;
            sim_task(BOARD, open_window, NULL);
            (void)sim_run(hesitation_ms, NULL);
        }
        if (listed(id, welcome ? "ready" : "")) {
            error = ask_kvm(jetkvm_power_button_pair, id);
            if (error != NULL) broken("the KVM does not pair: %s", error);
            if (!wait_for("\"phase\":\"idle\"", PATIENCE_MS)) broken("the KVM stays busy with pairing");
        }
        result = shown("lastSetup");
        say("the panel says \"%s\"", result);
        if (welcome && !sim.grave && result[0] == '\0') broken("no serious fault, but the list does not offer the button");
    }
    const bool paired = strcmp(result, "paired") == 0;
    if (paired && hold && !sim.board_ill) {
        const bool faulty = sim.faulty;
        sim.faulty = false;
        (void)sim_run(6000, NULL); /* the board tells the others within 5 s */
        if (board_window_open()) broken("the board is paired and still takes a new key");
        sim.faulty = faulty;
    }
    if (!welcome && strcmp(result, "hold-button") == 0) {
        const bool faulty = sim.faulty;
        const int life = sim.device[KVM].life;
        sim.faulty = false;
        if (ask_kvm(find, NULL) == NULL && listed(id, "ready") && sim.device[KVM].life == life) {
            broken("the list calls a board ready that has just refused");
        }
        if (!sim.grave && sim.wrong[0] == '\0') { /* else the KVM may not have saved the refusal */
            (void)wait_for("\"phase\":\"idle\"", PATIENCE_MS);
            sim_unplug();
            if (ask_kvm(find, NULL) == NULL && listed(id, "ready")) broken("after a restart the list calls a board ready that refused");
        }
        sim.faulty = faulty;
    }
    if (sim.presses > 0) broken("pairing presses");
    if (hold && strcmp(result, "hold-button") == 0 && board == sim.device[BOARD].life && sim.now < held_at + WINDOW_MS) {
        broken("wants a held button although it was held");
    }
    if (paired && !has_button(id)) broken("says paired, but the KVM has no button");
    if (paired && !list_empty()) broken("a wrong tap in the old list could replace the new button");
    if (!welcome && paired) broken("a board takes a new key although nobody held its button");
    if (welcome && strcmp(id, FINGER_ID) != 0 && !sim.grave && !paired) broken("no serious fault, but pairing fails: %s", result);
    return result;
}

/* ---- Scenarios. The faults end with calm(); after that everything has to work again. ---- */

static void calm(void)
{
    sim.faulty = false;
    (void)sim_run(CALM_MS, NULL);
    if (board_has_dead_link(CALM_MS - 10000)) broken("the board counts a dead connection for ever");
    if (!board_visible()) broken("the board is not visible");
    if (sim.device[KVM].restarts > 0 && !sim.hung) broken("the KVM had to restart itself");
}

static void next_press_works(void)
{
    if (sim.wrong[0] != '\0') return;
    tap("power-short");
    if (!is("pressed")) broken("the next press fails: %s", answer);
    (void)sim_run(20000, NULL);
    judge();
    if (sim.pressing) broken("the button stays pressed");
}

/* What was only in memory is gone, and with it the result of a press with an older button. */
static void power_cut_changes_nothing(void)
{
    if (sim.wrong[0] != '\0') return;
    say("both devices lose their power");
    sim_unplug();
    (void)sim_run(CALM_MS, kvm_on);
    if (shown("lastPress")[0] != '\0' && !sim.result_lost) broken("after a power cut the panel shows a result from before the pairing");
    next_press_works();
}

static void press(const char *first, const char *second)
{
    sim.faulty = true;
    const int life = sim.device[KVM].life;
    tap(first);
    if (finger && plan.count == 0 && !is("pressed")) broken("no fault, but the press fails: %s", answer);
    if (finger && plan.count == 0 && sim.finger_hold != 0) broken("the finger keeps the long hold time");
    if (second != NULL) {
        judge();
        tap(second);
    }
    calm();
    judge();
    if (life != sim.device[KVM].life) {
        (void)sim_run(KEPT_MS, NULL);
        if (shown("lastPress")[0] != '\0') broken("after a restart the panel shows an old result for ever");
    }
    next_press_works();
}
static void one_tap(void) { press("power-short", NULL); }
static void long_tap(void) { press("power-long", NULL); }
static void two_taps(void) { press("power-short", "power-short"); }
static void long_then_short(void) { press("power-long", "power-short"); }

/* The board has trouble half a minute before a long press, and its day is over
 * in the middle of it. Both restart the board, but only after the press. */
static void day_ends_in(int64_t ms) { sim.device[BOARD].born = sim.now + ms - DAY_MS; }
static void long_tap_at_a_bad_time(void)
{
    day_ends_in(33000);
    sim.faulty = true;
    (void)sim_run(10000, NULL);
    sim.faulty = false;
    (void)sim_run(18000, NULL);
    long_tap();
}

static void pair_new(const char *id, bool hold)
{
    sim.faulty = true;
    const char *result = pair(id, hold);
    calm();
    if (strcmp(result, "paired") != 0 && strcmp(result = pair(id, hold), "paired") != 0) {
        broken("the second pairing fails: %s", result);
    }
    power_cut_changes_nothing();
}
static void pair_relay(void) { pair_new(RELAY_ID, true); }
static void pair_finger(void) { sim.finger_there = true; pair_new(FINGER_ID, false); }

/* The owner walks from the board to his phone, and the board's day is over in the meantime. */
static void pair_slowly(void)
{
    day_ends_in(30000);
    hesitation_ms = 90000;
    pair_relay();
}

/* The same board again: whatever goes wrong, the button that worked still works. */
static void same_board(bool hold)
{
    sim.faulty = true;
    (void)pair(RELAY_ID, hold);
    calm();
    next_press_works();
}
static void pair_again(void) { same_board(false); }
static void pair_again_held(void) { same_board(true); }

/* From the board to a finger and back again, with nobody at the board. */
static void there_and_back(void)
{
    sim.finger_there = true;
    next_press_works();
    if (strcmp(pair(FINGER_ID, false), "paired") != 0) broken("the finger cannot replace the board");
    next_press_works();
    pair_new(RELAY_ID, false);
}

/* A second board is tried in place of the first one, which then comes back, with nobody at its button. */
static void other_board_and_back(void)
{
    sim.faulty = true;
    sim_swap_board();
    (void)pair(OTHER_ID, true);
    sim_swap_board();
    pair_new(RELAY_ID, false);
}

/* The same, but the second board cannot be paired, and a finger has the job in between. */
static void failed_board_and_back(const char *first, const char *second)
{
    sim.finger_there = true;
    sim.faulty = true;
    sim_swap_board();
    (void)pair(first, false);
    (void)pair(second, false);
    sim_swap_board();
    pair_new(RELAY_ID, false);
}
static void failed_board_then_finger(void) { failed_board_and_back(OTHER_ID, FINGER_ID); }
static void finger_then_failed_board(void) { failed_board_and_back(FINGER_ID, OTHER_ID); }

/* An AI agent names the number of presses it has read. Its call arrives twice,
 * and because no answer comes back it sends it once more after the press, and
 * again after a restart of the KVM. All of them together press once at most. */
static uint32_t agent_read;
static const char *press_once(const char *action) { return jetkvm_power_button_press_once(action, agent_read); }

static void agent_calls(const char *action)
{
    char before[32];
    const int count = tap_number(), life = sim.device[KVM].life;
    (void)snprintf(before, sizeof(before), "%s", shown("lastPress"));
    say("the agent sends %s, %u", action, (unsigned)agent_read);
    const char *error = ask_kvm(press_once, action);
    const int now = tap_number();
    if (life != sim.device[KVM].life || !call.over) return;
    if (error == NULL && (count != (int)agent_read || now != count + 1)) broken("a call with %u is accepted at %d", (unsigned)agent_read, count);
    if (error != NULL && now != count) broken("a refused call counts");
    if (error != NULL && strstr(panel, "\"phase\":\"idle\"") != NULL && strcmp(shown("lastPress"), before) != 0) {
        broken("a refused call changes the last result from \"%s\"", before);
    }
}

static void agent_waits(void)
{
    if (!wait_for("\"phase\":\"idle\"", PATIENCE_MS)) broken("the KVM stays busy with a press");
    (void)snprintf(answer, sizeof(answer), "%s", tap_number() > (int)agent_read ? shown("lastPress") : "not-accepted");
    say("the agent reads \"%s\"", answer);
    judge();
}

static void agent(const char *action)
{
    finger = has_button(FINGER_ID);
    wanted_ms = strcmp(action, "power-long") == 0 ? FORCE_MS : 500;
    sim.presses = 0;
    agent_read = (uint32_t)tap_number();
    sim.faulty = true;
    agent_calls(action);
    agent_calls(action);
    agent_waits();
    agent_calls(action);
    agent_waits();
    calm();
    sim_unplug();
    (void)sim_run(CALM_MS, kvm_on);
    agent_calls(action);
    agent_waits();
    if (sim.wrong[0] == '\0' && sim.presses == 0 && !sim.grave) broken("the agent's press never happens");
    next_press_works();
}
static void agent_short(void) { agent("power-short"); }
static void agent_long(void) { agent("power-long"); }

static void finger_tap(void) { sim.finger_there = true; one_tap(); }
static void finger_two_taps(void) { sim.finger_there = true; long_then_short(); }

static const char *const MOMENTS[] = { "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13", "14", "15",
                                       "16", "17", "18", "19", "20", "deaf" };
static int moment_of(const char *what, int count)
{
    sim.faulty = true;
    const int moment = fault(what, MOMENTS, count);
    sim.faulty = false;
    return moment;
}

/* Somebody's phone connects and stays. The board ends that, also when NimBLE has told it that there is nobody. */
static void stranger(void)
{
    sim.faulty = true;
    const bool failed = FAULT("stranger connects", "the board is told that it failed") != 0;
    sim.faulty = false;
    (void)sim_run(5000, board_visible);
    sim_stranger(failed);
    (void)sim_run(30000, NULL);
    if (sim_stranger_there()) broken("a stranger stays connected for ever");
    next_press_works();
}

/* "Load extension" in the menu. A flash that takes nothing must not keep the owner from his button. */
static const char *load_panel(const char *unused) { (void)unused; return jetkvm_power_button_show(true); }
static void panel_is_loaded(void)
{
    sim.faulty = true;
    const char *error = ask_kvm(load_panel, NULL);
    if (error != NULL) broken("the panel cannot be opened: %s", error);
    if (call.over && !jetkvm_power_button_shown()) broken("the panel is not there after it was loaded");
    calm();
    next_press_works();
}

/* The KVM forgets a result after ten minutes. A tap at that very moment gets
 * its own answer, and that one stays for its own ten minutes. */
static void tap_as_a_result_goes(void)
{
    const int moment = moment_of("second tap, in steps of 0.4 s", 20);
    next_press_works(); /* and 20 s more */
    (void)sim_run(KEPT_MS - 20000 - 8000 + 400 * moment, NULL);
    next_press_works();
    (void)sim_run(KEPT_MS / 2, NULL);
    if (strcmp(shown("lastPress"), "pressed") != 0) broken("the panel forgets a result too early");
    (void)sim_run(KEPT_MS / 2, NULL);
    if (shown("lastPress")[0] != '\0') broken("the panel shows an old result for ever");
}

/* After a day the board restarts itself; a tap at that very moment still
 * works, and a radio chip that has gone deaf does again. */
static void a_day(void)
{
    const int moment = moment_of("tap, in steps of 0.4 s", 21);
    sim.board_deaf = moment == 21;
    (void)sim_run(sim.device[BOARD].born + DAY_MS - sim.now - 3000 + 400 * moment, NULL);
    if (sim.board_deaf) (void)sim_run(3600 * 1000, NULL);
    next_press_works();
    (void)sim_run(3600 * 1000, NULL);
    if (sim.device[BOARD].restarts != 1) broken("%d restarts of the board in a day", sim.device[BOARD].restarts);
    if (sim.presses != 1) broken("the relay closed without a tap");
    if (shown("lastPress")[0] != '\0') broken("the panel shows an old result for ever");
}

enum { NOTHING, RELAY, FINGER };
/* most: with 3 faults some would each need ten minutes or more of computing, so they stop at 2 even in "deep". */
static const struct scenario { const char *name; void (*play)(void); int paired, most; } SCENARIOS[] = {
    { "short press", one_tap, RELAY, 3 },
    { "long press", long_tap, RELAY, 3 },
    { "long press at a bad time", long_tap_at_a_bad_time, RELAY, 2 },
    { "two presses", two_taps, RELAY, 3 },
    { "pairing", pair_relay, NOTHING, 3 },
    { "pairing slowly, as the board's day ends", pair_slowly, NOTHING, 2 },
    { "pairing the same board again", pair_again, RELAY, 3 },
    { "pairing the same board again, its button held", pair_again_held, RELAY, 2 },
    { "from the board to a finger and back", there_and_back, RELAY, 3 },
    { "to another board and back", other_board_and_back, RELAY, 2 },
    { "another board fails, a finger, and back", failed_board_then_finger, RELAY, 2 },
    { "a finger, another board fails, and back", finger_then_failed_board, RELAY, 2 },
    { "finger: pairing", pair_finger, NOTHING, 3 },
    { "finger: short press", finger_tap, FINGER, 3 },
    { "finger: long press, then a short one", finger_two_taps, FINGER, 3 },
    { "the panel is loaded", panel_is_loaded, RELAY, 3 },
    { "a stranger connects and stays", stranger, RELAY, 3 },
    { "a press as the last result goes", tap_as_a_result_goes, RELAY, 3 },
    { "a day later", a_day, RELAY, 3 },
    { "an agent sends its short press again and again", agent_short, RELAY, 2 },
    { "an agent sends its long press again and again", agent_long, RELAY, 2 },
};
#define COUNT (sizeof(SCENARIOS) / sizeof(SCENARIOS[0]))

/* ---- The search ---- */

static struct flash start[3][2]; /* what KVM and board have saved: nothing yet, a board, a finger */
static bool only_first;
static long runs;
static struct { char text[160]; long count; struct plan plan; } found[20];
static int found_count;

static void play(const struct scenario *scenario)
{
    sim_begin(&start[scenario->paired][KVM], &start[scenario->paired][BOARD], (uint64_t)scenario->paired);
    steps = 0;
    hesitation_ms = 0;
    memset(&clock_seen, 0, sizeof(clock_seen));
    clock_seen.life = accepted.life = -1;
    scenario->play();
    runs++;
}

static void note(void)
{
    int i = 0;
    while (i < found_count && strcmp(found[i].text, sim.wrong) != 0) ++i;
    if (i == (int)(sizeof(found) / sizeof(found[0]))) return;
    if (i == found_count) {
        found_count++;
        (void)snprintf(found[i].text, sizeof(found[i].text), "%s", sim.wrong);
        found[i].count = 0;
    }
    if (found[i].count++ == 0 || plan.count < found[i].plan.count) found[i].plan = plan;
}

/* Runs the plan, then the same with one more fault at every later step. */
static void search(const struct scenario *scenario, int more)
{
    play(scenario);
    if (sim.wrong[0] != '\0') {
        note();
        return; /* more faults would only repeat it */
    }
    if (more == 0 || plan.count == MAX_FAULTS) return;
    const int first = plan.count > 0 ? plan.fault[plan.count - 1].step + 1 : 0, last = steps;
    uint8_t *mine = malloc((size_t)last + 1);
    memcpy(mine, kinds, (size_t)last);
    const int at = plan.count++;
    for (int step = first; step < last; ++step) {
        for (int kind = 1; kind <= mine[step] && !(only_first && found_count > 0); ++kind) {
            plan.fault[at].step = step;
            plan.fault[at].kind = kind;
            search(scenario, more - 1);
        }
    }
    plan.count = at;
    free(mine);
}

/* True when no rule was broken. */
static bool try(const struct scenario *scenario, int faults)
{
    const clock_t began = clock();
    if (faults > scenario->most) faults = scenario->most;
    runs = found_count = 0;
    plan.count = 0;
    search(scenario, faults);
    if (only_first) {
        if (found_count > 0) printf("%s, %d faults: %s\n", scenario->name, found[0].plan.count, found[0].text);
        return found_count == 0;
    }
    printf("%s  %s: %ld runs, up to %d faults, %.1f s\n", found_count > 0 ? "FAILED" : "ok    ", scenario->name, runs, faults,
           (double)(clock() - began) / CLOCKS_PER_SEC);
    for (int i = 0; i < found_count; ++i) {
        printf("  %ld runs: %s. The shortest:\n", found[i].count, found[i].text);
        plan = found[i].plan;
        verbose = true;
        play(scenario);
        verbose = false;
    }
    fflush(stdout);
    return found_count == 0;
}

/* The calm pairing that the other scenarios start from. */
static void prepare(void)
{
    static const struct scenario RELAY_FIRST = { "", pair_relay, NOTHING, 0 }, FINGER_FIRST = { "", pair_finger, NOTHING, 0 };
    for (int paired = RELAY; paired <= FINGER; ++paired) {
        play(paired == RELAY ? &RELAY_FIRST : &FINGER_FIRST);
        if (sim.wrong[0] != '\0') {
            printf("%spairing without any fault: %s\n", only_first ? "" : "FAILED  ", sim.wrong);
            exit(1);
        }
        start[paired][KVM] = sim.device[KVM].flash;
        start[paired][BOARD] = sim.device[BOARD].flash;
    }
}

int main(int argc, char **argv)
{
    const char *how = argc > 1 ? argv[1] : "2";
    if (strcmp(how, "list") == 0) {
        for (size_t i = 0; i < COUNT; ++i) printf("%s\n", SCENARIOS[i].name);
        return 0;
    }
    only_first = strcmp(how, "mistake") == 0;
    const int most = only_first ? 2 : atoi(how);
    bool good = true;
    prepare();
    /* few faults first when looking for a mistake: that is quick and gives short stories */
    for (int faults = only_first ? 0 : most; faults <= most && (good || !only_first); ++faults) {
        for (size_t i = 0; i < COUNT && (good || !only_first); ++i) {
            if (argc > 2 && strcmp(SCENARIOS[i].name, argv[2]) != 0) continue;
            good = try(&SCENARIOS[i], faults) && good;
        }
    }
    return good ? 0 : 1;
}
