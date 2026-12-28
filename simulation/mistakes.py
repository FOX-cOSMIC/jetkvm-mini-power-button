"""Builds the programs with one deliberate mistake each and runs the test that has to notice it.
Some mistakes are there to show that a safety net holds: with those the test has to pass.

usage: mistakes.py build | run [name] ...
"""
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from paths import REPO, RUN, WORK

NEG = f'{WORK}/mistakes'
BOARD, CLIENT, BUTTON = ('components/pb_board/pb_board.c', 'components/pb_client/pb_client.c',
                         'components/jetkvm_power_button/jetkvm_power_button.c')

HANGS = ('vTaskDelay(pdMS_TO_TICKS(s_hold_ms));', 'vTaskDelay(s_hold_ms < 1000 ? portMAX_DELAY : pdMS_TO_TICKS(s_hold_ms));')
# name: (program, file, [(right, wrong)], test, what the test must say; None: it must pass)
MISTAKES = {
    'fixed address type': ('kvm', CLIENT, [('{ .type = target->address_type }', '{ .type = BLE_ADDR_RANDOM }')],
        'pairing.py finger_public 2', "pairing: 'not-reached' instead of 'paired'"),
    'key without a window': ('board', BOARD, [
        ('const bool open = link != NULL && s_window_open;', 'const bool open = link != NULL;'),
        ('link->has_new_key && s_window_open &&', 'link->has_new_key &&')],
        'pairing.py window_closed 2', "without the button on the board: 'paired' instead of 'hold-button'"),
    'never asks again': ('kvm', CLIENT, [(
        'if (rc == 0) rc = check_relay_key(key);\n    if (rc == BLE_HS_ERR_ATT_BASE + PB_ATT_ERR_AUTH) {', 'if (rc == 0) {')],
        'pairing.py cut_at_proof 2', "pairing: 'hold-button' instead of 'paired'"),
    'button remembered too early': ('kvm', BUTTON, [(
        '    pb_client_pair(target, &RADIO', '    (void)save_target("target", target); s_target = *target; s_configured = true;\n    pb_client_pair(target, &RADIO')],
        'pairing.py pair_new_fails 2', 'old button stays'),
    'key counts without proof': ('board', BOARD, [(
        '        link->has_new_key = true;\n', '        link->has_new_key = true;\n        memcpy(s_key, key, sizeof(s_key)); s_has_key = true;\n')],
        'pairing.py stranger 2', "own KVM still works: 'refused' instead of 'pressed'"),
    'new key for the same board': ('kvm', BUTTON, [('            const uint8_t *key = known_key(s_choice.address);\n', '            const uint8_t *key = NULL;\n')],
        'pairing.py pair_again 2', "press: 'refused' instead of 'pressed'"),
    'strangers may stay for ever': ('board', BOARD, [('#define LINK_MAX_MS 20000 ', '#define LINK_MAX_MS 2000000 ')],
        'pairing.py stranger_occupies 2', "press: 'not-pressed' instead of 'pressed'"),
    'no restart': ('board', BOARD, [('#define CARE_LOST_MS 40000 ', '#define CARE_LOST_MS 4000000 ')],
        'pairing.py board_radio_silent 2', 'board restarts itself: False'),
    'wrong length': ('board', BOARD, [('    s_hold_ms = hold_ms;\n', '    s_hold_ms = 11000;\n')],
        'pairing.py relay_quiet 2', 'press length'),
    'wifi setup settings stay': ('kvm', CLIENT, [('    take_over_settings();\n', '    (void)take_over_settings; ble_hs_cfg.sync_cb = on_sync;\n')],
        'pairing.py after_wifi_setup 2', "pairing: 'not-reached' instead of 'paired'"),
    'command stays valid': ('board', BOARD, [('.nonce = new_nonce() };', '.nonce = 7 };')],
        'attack.py', 'FAILED lost command'),
    'a restart forgets the press': ('kvm', BUTTON, [('saved = set_last_press("unclear");\n', 'saved = true;\n')],
        'pairing.py kvm_power_cut 6', 'after the restart'),
    'no memory of presses': ('board', BOARD, [('    s_status.last_id = id;\n', '    s_status.last_id = 0;\n')],
        'press.py cut 3 2', 'presses for 1 taps'),
    'guard timer missing': ('board', BOARD, [HANGS, ('    restart("the guard timer opened the relay");\n', '')],
        'pairing.py guard_timer 2', "relay: 'still closed' instead of 'open'"),
    'restarts after each press': ('board', BOARD, [(
        '        ESP_LOGI(TAG, "press over,', '        esp_restart();\n        ESP_LOGI(TAG, "press over,')],
        'pairing.py relay_quiet 2', '1 restarts by itself'),
    'late break goes unnoticed': ('kvm', CLIENT, [('return bot_set_hold(0, &answer) == 0 ?', 'return bot_set_hold(0, &answer) >= 0 ?')],
        'pairing.py finger_odd 1 1 17', "press: 'pressed' instead of 'unclear'"),
    'press task hangs': ('board', BOARD, [HANGS], 'pairing.py guard_timer 2', None),
    'a day has a minute': ('board', BOARD, [('(24 * 3600 * 1000LL)', '60000')], 'pairing.py fresh_start 2', None),
    'fast clocks': ('kvm', BUTTON, [('#define JOB_MAX_MS 300000U', '#define JOB_MAX_MS 25000U'),
                                    ('#define RESULT_KEPT_MS 600000U', '#define RESULT_KEPT_MS 15000U')],
        'pairing.py kvm_clocks 2', None),
}


def image(name):
    return f"{RUN}/mistake_{name.replace(' ', '_')}"


def shell(command, **kwargs):
    return subprocess.run(['bash', '-c', command], capture_output=True, text=True, **kwargs)


def build(names):
    if not os.path.exists(f'{WORK}/idf'):
        sys.exit(f'ESP-IDF is missing in {WORK}: run simulation/setup.sh first')
    # same layout as the repository; the build folders stay, so that only the first build is slow
    for folder in ('firmware', 'simulation/kvm-sim', 'jetkvm-mini/patches'):
        os.makedirs(f'{NEG}/{folder}', exist_ok=True)
        subprocess.run(['rsync', '-a', '--delete', '--exclude', 'build-sim', f'{REPO}/{folder}/', f'{NEG}/{folder}/'], check=True)
    for path in (BOARD, CLIENT, BUTTON):
        os.utime(f'{NEG}/firmware/{path}')  # rsync gave them their old time: what an earlier run compiled would stay
    failed = 0
    for name in names:
        program, path, changes, *_ = MISTAKES[name]
        if os.path.exists(f'{image(name)}.bin'):
            os.remove(f'{image(name)}.bin')
        with open(f'{REPO}/firmware/{path}') as file:
            right = wrong = file.read()
        for old, new in changes:
            assert wrong.count(old) == 1, (name, old, wrong.count(old))
            wrong = wrong.replace(old, new)
        with open(f'{NEG}/firmware/{path}', 'w') as file:
            file.write(wrong)
        app = {'kvm': 'simulation/kvm-sim', 'board': 'firmware/relay-board'}[program]
        done = shell(f'. {REPO}/simulation/env.sh && cd {NEG}/{app} && idf.py -B build-sim -D SDKCONFIG=build-sim/sdkconfig '
                     f'-D SDKCONFIG_DEFAULTS=sdkconfig.sim -D IDF_TARGET=esp32c3 build > {image(name)}.log 2>&1 && '
                     f'cd build-sim && cp pb_*.elf {image(name)}.elf && esptool --chip esp32c3 merge-bin -o {image(name)}.bin --pad-to-size 4MB @flash_args > /dev/null')
        with open(f'{NEG}/firmware/{path}', 'w') as file:
            file.write(right)
        failed += done.returncode != 0
        print(name, 'built' if done.returncode == 0 else f'NOT built, see {image(name)}.log', flush=True)
    sys.exit(1 if failed else 0)


def one(name):
    program, _, _, test, words = MISTAKES[name]
    if not os.path.exists(f'{image(name)}.bin'):
        return False, f'NOT BUILT  {name}'
    variable = {'kvm': 'PB_KVM', 'board': 'PB_BOARD'}[program]
    done = shell(f'cd {REPO}/simulation; {variable}={image(name)}.bin {sys.executable} {test}')
    if words is None:
        return done.returncode == 0, f"{'as wanted  ' if done.returncode == 0 else 'NOT PASSED '} {name}: {test} -> {done.stdout[:400]}"
    said = next((line.strip() for line in done.stdout.splitlines() if words in line), None)
    seen = said is not None and done.returncode != 0 and (not test.startswith('pairing') or ': 0 of ' in done.stdout)
    return seen, f"{'noticed    ' if seen else 'NOT NOTICED'} {name}: {test} -> {(said or done.stdout)[:400]}"


def run(names):
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(one, names))
    for _, text in results:
        print(text)
    print(f'{sum(ok for ok, _ in results)} of {len(results)} deliberate mistakes gave the wanted result')
    sys.exit(0 if all(ok for ok, _ in results) else 1)


if __name__ == '__main__':
    {'build': build, 'run': run}[sys.argv[1]](sys.argv[2:] or list(MISTAKES))
