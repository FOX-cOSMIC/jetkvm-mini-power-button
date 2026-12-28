"""Puts one deliberate mistake at a time into the firmware; the fault search has to notice each of them.

usage: mistakes.py      run.sh runs it; PB_WORK names the work folder
"""
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
PARTS = f'{os.path.dirname(HERE)}/firmware/components'
WORK = f"{os.environ['PB_WORK']}/tests/mistakes"
BOARD, CLIENT, BUTTON = 'pb_board/pb_board.c', 'pb_client/pb_client.c', 'jetkvm_power_button/jetkvm_power_button.c'

PRESS = '''        const uint8_t press[3] = { 0x57, 0x01, 0x00 };
        rc = bot_ask(press, sizeof(press), BOT_ANSWER_MS + hold_s * 1000U, &answer);
'''
MISTAKES = {  # name: (file, right, wrong)
    'the board forgets the press number': (BOARD, '    s_status.last_id = id;\n', '    s_status.last_id = 0;\n'),
    'the relay closes before the number is saved': (BOARD, '    if (save() != ESP_OK) {\n        s_status = before;',
        '    relay_set(true); relay_set(false);\n    if (save() != ESP_OK) {\n        s_status = before;'),
    'an interrupted press counts as done': (BOARD, 'PB_STATE_INTERRUPTED : saved.state', 'PB_STATE_DONE : saved.state'),
    'every press is a long one': (BOARD, '    s_hold_ms = hold_ms;\n', '    s_hold_ms = 11000;\n'),
    'a connection that NimBLE reported as failed stays': (BOARD,
        '        if (!known) (void)ble_gap_terminate(event->connect.conn_handle, BLE_ERR_REM_USER_CONN_TERM);\n', '        (void)known;\n'),
    'the relay closes without the guard timer': (BOARD, '* 1000U) == ESP_OK;\n', '* 1000U) != 12345;\n'),
    'the board keeps a new key only in memory': (BOARD,
        'esp_err_t error = nvs_set_blob(nvs, "key", link->new_key, sizeof(link->new_key));', 'esp_err_t error = ESP_OK;'),
    'the board does not restart when Bluetooth is broken': (BOARD, '#define CARE_LOST_MS 40000 ', '#define CARE_LOST_MS 40000000 '),
    'the board does not notice that its NimBLE hangs': (BOARD, '        if (!host_alive()) well = false;\n', '        (void)host_alive();\n'),
    'no random number before the connection is reported': (BOARD, 'const link_t *link = link_for(conn);', 'const link_t *link = link_of(conn);'),
    'the daily restart does not look what is going on': (BOARD, '    if (idle) {\n', '    if (idle || true) {\n'),
    'the daily restart does not look for a press': (BOARD, 'idle = s_status.state != PB_STATE_PRESSING && ', 'idle = '),
    'the daily restart does not look for an open window': (BOARD, 'idle = s_status.state != PB_STATE_PRESSING && !s_window_open;',
        'idle = s_status.state != PB_STATE_PRESSING;'),
    'the board restarts in the middle of a press when Bluetooth is broken': (BOARD, '== pdTRUE && s_status.state == PB_STATE_PRESSING) {', '== pdTRUE && false) {'),
    'the restart of a broken board waits for the lock for ever': (BOARD, 'pdMS_TO_TICKS(LOCK_MS)) == pdTRUE', 'portMAX_DELAY) == pdTRUE'),
    'the end of the pairing window waits for the lock for ever': (BOARD, 'pdMS_TO_TICKS(LOCK_MS)) != pdTRUE', 'portMAX_DELAY) != pdTRUE'),
    'the board waits until a clock that jumped back has caught up': (BOARD, 'return since >= 0 ? since : INT64_MAX;', 'return since;'),
    'a connection that ends before it was reported keeps its place': (BOARD, 'event->connect.status != 0 || ms_since(', 'event->connect.status == 0 && ms_since('),
    'the KVM forgets that it has sent the command': (CLIENT, 'job->maybe_sent = true;\n        rc = write_value', 'rc = write_value'),
    'a sent command counts as a press': (CLIENT, 'job->maybe_sent ? PB_RESULT_UNKNOWN', 'job->maybe_sent ? PB_RESULT_DONE'),
    'pairing does not ask whether the board has the key': (CLIENT, '    if (rc == 0) rc = check_relay_key(key);\n    if (rc == BLE_HS_ERR_ATT_BASE + PB_ATT_ERR_AUTH) {',
        '    if (rc == 0) {'),
    'Bluetooth is stopped although it never ran': (CLIENT, '    if (s_host_ran) {\n', '    if (s_host_ran || true) {\n'),
    'any message counts as the answer of the finger': (CLIENT, 'event->notify_rx.attr_handle == s_read_handle &&', 'true &&'),
    'a second answer of the finger passes for the press': (CLIENT,
        '        vTaskDelay(pdMS_TO_TICKS(1000));\n' + PRESS + '        if (rc == 0 && s_answer_length >= BOT_STATE_LENGTH) rc = BLE_HS_EBADDATA;', PRESS),
    'the finger presses in the connection in which it was told how long': (CLIENT,
        '            report->last_error = rc != 0 ? rc : BLE_HS_EBADDATA;\n            return STEP_AGAIN;\n',
        '            if (rc != 0 || answer != BOT_OK) return STEP_AGAIN;\n'),
    'a finger that does not say its hold time is trusted': (CLIENT, '#define BOT_STATE_LENGTH 11 ', '#define BOT_STATE_LENGTH 10 '),
    'the finger is not given time for a long press': (CLIENT, '    if (hold_s == 0) return PB_RESULT_DONE;\n', '    if (hold_s < 99) return PB_RESULT_DONE;\n'),
    'the same board gets a new key': (BUTTON, '            const uint8_t *key = known_key(s_choice.address);\n', '            const uint8_t *key = NULL;\n'),
    'a board that has our key is shown as locked': (BUTTON, 's_found[at].state = PB_FOUND_READY;', '(void)0;'),
    'a board that refused the key is shown as ready': (BUTTON, 'PB_TARGET_RELAY) s_has_pending = false;', 'PB_TARGET_RELAY) (void)0;'),
    'after a restart a board that refused the key is shown as ready': (BUTTON,
        '        if (target->kind == PB_TARGET_RELAY) forget_record("pending");\n', ''),
    'the panel is not loaded when the flash takes nothing': (BUTTON,
        'if (save("shown", &shown, sizeof(shown)) != ESP_OK) ESP_LOGW(TAG, "a restart will forget whether the panel is loaded");',
        'if (save("shown", &shown, sizeof(shown)) != ESP_OK) return "Saving failed";'),
    'nothing on flash says that a press is under way': (BUTTON, 'const bool saved = set_last_press("unclear");\n', 'const bool saved = true;\n'),
    'the result is kept without the number of its press': (BUTTON, '        s_presses = result.presses;\n', '        s_presses = esp_random() >> 2;\n'),
    'the KVM says not-pressed when it cannot save the result': (BUTTON, '    return save("result", &result, sizeof(result)) == ESP_OK;\n',
        '    if (save("result", &result, sizeof(result)) == ESP_OK) return true;\n'
        '    (void)strlcpy(s_last_press, "not-pressed", sizeof(s_last_press));\n    return false;\n'),
    'the KVM forgets the relay board that is replaced': (BUTTON,
        'if (s_configured && s_target.kind == PB_TARGET_RELAY && memcmp(s_target.address, target->address, 6) != 0) {', 'if (false) {'),
    'an old result stays on the panel': (BUTTON, '#define RESULT_KEPT_MS 600000U\n', '#define RESULT_KEPT_MS 6000000U\n'),
    'after a restart an old result stays on the panel': (BUTTON,
        "    if (s_last_press[0] != '\\0') (void)esp_timer_start_once(s_forget_timer, RESULT_KEPT_MS * 1000ULL);\n", ''),
    'the end of the last result takes the new one with it': (BUTTON, '            (void)esp_timer_stop(s_forget_timer);\n', ''),
    'the result of the button before comes back': (BUTTON, '    (void)set_last_press(""); /* it may be about another button */\n', ''),
    'the KVM says paired although it could not save the button': (BUTTON,
        '    if (save_target("target", target) != ESP_OK) return "not-saved";\n', '    (void)save_target("target", target);\n'),
    'the board takes a new key also after pairing': (BOARD, '    s_has_key = true;\n    close_window();\n', '    s_has_key = true;\n'),
    'the board takes a new key also after its KVM came again': (BOARD,
        '        paired = s_window_open; /* the same KVM again: it keeps its key */\n        close_window();\n', '        paired = s_window_open;\n'),
    'the list stays on the panel after a press': (BUTTON, '            s_found_count = 0;\n            (void)esp_timer_stop', '            (void)esp_timer_stop'),
    'the list stays on the panel after pairing': (BUTTON, '    s_found_count = 0; /* one stray tap in the old list would replace it */\n', ''),
    'the finger keeps the long hold time': (CLIENT, 'return bot_set_hold(0, &answer) == 0 ?', 'return (void)answer, true ?'),
    'a long press of the finger is never confirmed': (CLIENT, 'return bot_set_hold(0, &answer) == 0 ?', 'return bot_set_hold(0, &answer) == 99 ?'),
    'a link that broke late in a long press goes unnoticed': (CLIENT, 'return bot_set_hold(0, &answer) == 0 ?', 'return bot_set_hold(0, &answer) >= 0 ?'),
    'a call that comes again presses again': (BUTTON, 'presses != NULL && *presses != s_presses', 'false'),
    'a press does not count': (BUTTON, '            s_presses++;\n', ''),
    'a call that comes again presses again after a restart': (BUTTON, 'if (saved || !s_once) pb_client_press', 'if (saved || true) pb_client_press'),
    'a tap does nothing when the flash takes nothing': (BUTTON, 'if (saved || !s_once) pb_client_press', 'if (saved) pb_client_press'),
    'a refused call takes the last result with it': (BUTTON, '        error = "The number of presses has changed";\n',
        '        error = "The number of presses has changed";\n        s_last_press[0] = \'\\0\';\n'),
    'nobody learns how long ago the press was': (BUTTON, '    s_press_ended_us = esp_timer_get_time();\n', ''),
    'after a restart the KVM makes up how long ago the press was': (BUTTON,
        "if (state->last_press[0] != '\\0' && s_press_ended_us >= 0) {", "if (state->last_press[0] != '\\0') {"),
    'after a restart the KVM makes up what the last press was': (BUTTON, 'static const char *s_action;', 'static const char *s_action = "power-short";'),
    'the KVM keeps the action of a press that it has forgotten': (BUTTON,
        "if (s_phase == PHASE_PRESSING || s_last_press[0] != '\\0') state->action", 'state->action'),
    'the KVM takes a force-off for a short press': (BUTTON, 's_action = is_long ? "power-long" : "power-short";', 's_action = "power-short";'),
    'the KVM hangs for ever with Bluetooth': (BUTTON, '    (void)esp_timer_start_once(s_job_timer, JOB_MAX_MS * 1000ULL);\n', ''),
}


def try_out(number, name):
    file, right, wrong = MISTAKES[name]
    folder = f'{WORK}/{number}'
    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(PARTS, f'{folder}/components')
    path = f'{folder}/components/{file}'
    with open(path) as source:
        text = source.read()
    if text.count(right) != 1:
        return False, 'the firmware has changed: adapt this mistake'
    with open(path, 'w') as source:
        source.write(text.replace(right, wrong))
    built = subprocess.run([f'{HERE}/build.sh', f'{folder}/components', f'{folder}/search'], capture_output=True, text=True)
    if built.returncode != 0:
        return False, f'does not build\n{built.stderr}'
    done = subprocess.run([f'{folder}/search', 'mistake'], capture_output=True, text=True)
    return done.returncode == 1, done.stdout.strip() or f'nothing noticed, exit code {done.returncode}'


with ThreadPoolExecutor(5) as pool:
    results = list(pool.map(try_out, range(len(MISTAKES)), MISTAKES))
for name, (noticed, said) in zip(MISTAKES, results):
    print(f"{'ok    ' if noticed else 'FAILED'}  mistake noticed: {name} -> {said}")
sys.exit(0 if all(noticed for noticed, _ in results) else 1)
