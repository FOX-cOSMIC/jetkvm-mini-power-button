"""Pairs a simulated KVM with its button, then presses many times and counts.

usage: press.py <scenario> <presses for each pair> <pairs>
PB_KVM and PB_BOARD name other firmware images, for deliberately broken ones.
"""
import asyncio
import json
import sys
import time

from chips import PRESS_MS, SLACK_MS, emulator_stopped, expect, fits, relay_presses
from pairing import allowance, BUSY, explain, honest, is_press, POOR, run_cases, World
from paths import RUN

# loss: share of lost packets. pauses: (mean gap s, length s) in which Wi-Fi owns the radio.
# wanted, least: what the KVM should say, and in which share of the presses at least. Where the radio is
# bad, the share is a little below the measured one (poor 77 %, stubborn_relay 88 %, finger and finger_long 92 %,
# stubborn 81 %, 16 to 109 presses each): the test fails when a change makes pressing worse.
LONG = dict(action='power-long')
SCENARIOS = {
    'quiet':          dict(loss=0.02, least=1.0),
    'video':          BUSY,
    'poor':           dict(POOR, least=0.6),
    'dropouts':       dict(loss=0.30, pauses=(6.0, 5.0)),
    'cut':            dict(loss=0.10, cut=True),
    'cut_long':       dict(LONG, loss=0.10, cut=True),
    'long':           dict(LONG, **BUSY),
    'power_cut':      dict(LONG, loss=0.10, power_cut=True, wanted='unclear'),
    'board_off':      dict(loss=1.0, wanted='not-pressed', least=1.0),
    'stubborn_relay': dict(POOR, stubborn=True, least=0.6),
    'finger_quiet':   dict(loss=0.05, bot=True, least=1.0),
    'finger':         dict(BUSY, bot=True, least=0.75),
    'finger_long':    dict(LONG, **BUSY, bot=True, least=0.75),
    'finger_cut':     dict(loss=0.10, cut=True, bot=True, wanted='unclear'),
    'stubborn':       dict(BUSY, bot=True, stubborn=True, least=0.6),
}
rows = []


async def press(world, plan, action):
    kvm, button = world.kvms[0], (world.boards + world.bots)[0]
    seen, cut = (len(button.log) if world.boards else len(button.presses)), plan.get('cut', False)

    def on_data(data):
        nonlocal cut
        if cut and is_press(data):
            cut = False
            world.radio.silence(6.0)  # the answer is lost and the link dies

    world.radio.on_central_data = on_data
    world.weather(plan['loss'], plan.get('pauses'))
    pressing = asyncio.create_task(kvm.press(action))
    if plan.get('power_cut'):
        end = time.monotonic() + 60
        while not button.busy() and time.monotonic() < end:
            await asyncio.sleep(0.05)
        await asyncio.sleep(world.random.uniform(0.3, PRESS_MS[action] / 1000 - 1))
        await world.restart(button)
    said = await pressing
    world.weather(0.0)
    await world.lengths()  # waits until the button is at rest
    await asyncio.sleep(2.5)  # the pause of the board after a press is over
    presses = relay_presses(button, seen) if world.boards else button.presses[seen:]
    if plan.get('cut'):
        expect('link was cut', not cut or said == 'not-pressed', True)
    return dict(said=said, presses=presses, **kvm.report('press'))


async def pair(name, number, count):
    plan = SCENARIOS[name]
    bot = plan.get('bot', False)
    world = World(name, number)
    world.weather()
    try:
        await world.fill(1, 0 if bot else 1, [dict()] if bot else [])
        kvm, button = world.kvms[0], (world.boards + world.bots)[0]
        expect('pairing', await kvm.pair(button.id, None if bot else button), 'paired')
        kvm.controller.stubborn = plan.get('stubborn', False)
        if bot:
            button.lets_go = True  # the KVM must not hang up before the arm is up again
        for _ in range(count):
            row = await press(world, plan, plan.get('action', 'power-short'))
            honest(row['said'], len(row['presses']))  # a false word is never the emulator's fault
            if row['said'] != plan.get('wanted', 'pressed') and (await emulator_stopped((*world.kvms, *world.boards)))[0]:
                raise TimeoutError('a chip stands still')
            rows.append(dict(row, scenario=name, pair=number))
        expect('trouble', world.trouble(), '')
        return None, count
    except Exception as error:
        return await explain(world, error, f'{RUN}/fail_press_{name}_{number}.log'), None
    finally:
        await world.close()


async def main():
    name, count, pairs = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    plan = SCENARIOS[name]
    wanted, least, target = plan.get('wanted', 'pressed'), plan.get('least', 0.95), PRESS_MS[plan.get('action', 'power-short')]
    counted, excused, _ = await run_cases(range(pairs), lambda n: pair(name, n, count), pairs)
    with open(f'{RUN}/press_{name}.json', 'w') as file:
        json.dump(rows, file)
    done = [error for error, _ in counted.values()]
    print(f'{name}: {done.count(None)} of {pairs}, {len(excused)} excused (pairs of devices with {count} presses each)')
    for text in excused:
        print(f'   {text}')
    for error in filter(None, done):
        print(f'   {error}')
    for said in dict.fromkeys(r['said'] for r in rows):
        chosen = [len(r['presses']) for r in rows if r['said'] == said]
        print(f'   reported "{said}": {len(chosen)}, real presses for each: { {n: chosen.count(n) for n in sorted(set(chosen))} }')
    times = sorted(r['ms'] / 1000 for r in rows if r['said'] == 'pressed')
    if times:
        print(f'   seconds: mean {sum(times)/len(times):.1f}, 95% below {times[int(len(times) * .95)]:.1f}, longest {times[-1]:.1f}')
    lengths = [ms for r in rows for ms in r['presses']]
    if lengths:
        print(f'   press length ms (wanted {target}): {min(lengths)} to {max(lengths)}')
    if rows:
        print(f'   links for each press: mean {sum(r.get("links", 0) for r in rows)/len(rows):.1f}, most {max(r.get("links", 0) for r in rows)}')
        print(f'   Bluetooth restarts: {sum(r.get("starts", 1) - 1 for r in rows)}')
    whole = sorted(ms for ms in lengths if ms != -1)
    share = sum(r['said'] == wanted for r in rows) / len(rows) if rows else 0
    wrong = {
        'more than one press': sum(len(r['presses']) > 1 for r in rows),
        '"pressed" without a press': sum(r['said'] == 'pressed' and len(r['presses']) != 1 for r in rows),
        '"not pressed" or "refused" but pressed': sum(r['said'] not in ('pressed', 'unclear') and bool(r['presses']) for r in rows),
        # -1: the power was cut. The finger's arm may go up early with the link, but then "pressed" is wrong.
        'wrong press length': sum(ms != -1 and not fits(ms, target) and
                                  not (plan.get('bot') and r['said'] == 'unclear' and ms < target)
                                  for r in rows for ms in r['presses']),
        'typical press length off': int(bool(whole) and abs(whole[len(whole) // 2] - target) > SLACK_MS),
        'pair with an error': len(done) - done.count(None),
        'planned pair without a result': pairs - len(counted),
        'more excused than allowed': int(len(excused) > allowance(range(pairs))),
        f'only {share:.0%} "{wanted}" instead of {least:.0%}': int(share < least),
    }
    print('   verdict:', ', '.join(f'FAILED {n}x {what}' for what, n in wrong.items() if n) or f'passed ({share:.0%} "{wanted}")')
    sys.exit(1 if any(wrong.values()) else 0)


if __name__ == '__main__':
    asyncio.run(main())
