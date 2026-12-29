"""The Mini loses its network in every way that a router can fail, and must come back by itself. Scenarios for real.py;
real.py says how the router goes away. Each one says after how many seconds the Mini was back."""
import asyncio
import http.client
import re
import time

from chips import expect

SECONDS = {'router_away': 1500, 'router_late': 900, 'router_refuses': 1200, 'no_address': 1200, 'short_failures': 900,
           'radio_chip_restarts': 1800, 'dead_link': 1300, 'wifi_and_press': 900, 'driver_spins': 1500}
BACK = 180  # s, so long may it take after the router is as it should be
DEAD = 360  # s, so long may it take when nothing tells the Mini that its connection is dead


def count(kvm, word, since=0):
    return sum(word in text for _, text in kvm.log[since:])


async def back(kvm, started=None):
    """The router is as it should be again. Returns how many seconds later the Mini answers over the network."""
    seen, start = len(kvm.log), time.monotonic()
    await kvm.router()
    await kvm.online(seen, BACK)
    return time.monotonic() - start


async def gone(kvm, trouble='away'):
    """The router fails; returns when the Mini has noticed."""
    seen = len(kvm.log)
    await kvm.router(trouble)
    await kvm.says('Wi-Fi disconnected', seen, 60)


def clashes(kvm, since=0):
    """Where the Mini searched for a Wi-Fi network or joined one while its button used Bluetooth, by the radio chip's own
    log: there, a search at 5 GHz can restart the real chip (ESP-IDF issue 19016). The Wi-Fi setup over Bluetooth, which
    JetKVM has built that way, does not count."""
    lines = [text for _, text in kvm.log[since:] if 'C5: ' in text or 'provisioning started' in text]
    found, wifi, bluetooth = [], '', False
    for number, text in enumerate(lines):
        if 'ESP Bluetooth MAC addr' in text:
            bluetooth, orders = not any('provisioning started' in later for later in lines[number:number + 60]), 0
        elif 'RPC Req [0x183] received' in text and bluetooth:  # the second one after that switches it off
            orders += 1
            bluetooth = orders < 2
        elif match := re.search(r'RPC Req \[(0x11e|0x11a)\] received', text):
            wifi = 'search' if match[1] == '0x11e' else 'join'
        elif re.search(r'sta scan done|Sta mode (dis)?connected|ROM:', text):
            wifi = ''
        else:
            continue
        if wifi and bluetooth:
            found.append(wifi)
    return found


async def ready(w, debugged='esp32c5'):
    w.debugged = (debugged,)
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    return kvm, board


async def still_presses(w, kvm, before=()):
    """The button works as before, and the Mini has not started again."""
    expect('press afterwards', await kvm.press(), 'pressed')
    expect('presses', (await w.lengths())[0], [*before, 500])
    expect('starts', kvm.starts(), 1 + count(kvm, '@OFF'))


# ---- 9: the router ------------------------------------------------------------
async def router_away(w):
    """For one minute, ten minutes, three hours. The three hours pass on clocks that run much faster."""
    kvm, _ = await ready(w)
    seconds, rate = ((60, None), (600, None), (3 * 3600, 40))[w.number % 3]
    def clock(since):
        """What the Mini's own clock says in its log, in seconds."""
        return [int(match[1]) / 1000 for _, text in kvm.log[since:] if (match := re.match(r'[IWE] \((\d+)\)', text))]
    seen, start = len(kvm.log), time.monotonic()
    await gone(kvm)
    lost = clock(seen)[-1]
    if seconds > 60:
        await kvm.says('BLE Wi-Fi provisioning started', seen, 300)
    setup = f', Wi-Fi setup over Bluetooth after {clock(seen)[-1] - lost:.0f} s' if seconds > 60 else ''
    if rate:
        await kvm.hurry(rate)
        while clock(seen)[-1] - lost < seconds:
            await asyncio.sleep(1)
        await kvm.hurry()
    else:
        await asyncio.sleep(max(0, start + seconds - time.monotonic()))
    searches, away = count(kvm, 'Wi-Fi scan done', seen), clock(seen)[-1] - lost
    took = await back(kvm)
    await still_presses(w, kvm)
    return f'{seconds} s, {away:.0f} s without Wi-Fi by its own clock, {searches} searches{setup}, back after {took:.0f} s'


async def router_late(w):
    """Router and Mini get their power back together, and the router needs two minutes to start."""
    kvm, _ = await ready(w)
    await kvm.power_off()
    kvm.log.append((time.monotonic(), '@OFF'))
    kvm.fault = 'away'
    seen = len(kvm.log)
    starting = asyncio.create_task(kvm.start())
    await kvm.says('@ROUTER away', seen, 60)
    await kvm.says('Wi-Fi scan done', seen, 120)
    await asyncio.sleep(120)
    expect('no address yet', count(kvm, 'Wi-Fi link:', seen), 0)
    start = time.monotonic()
    await kvm.router()
    await starting
    took = time.monotonic() - start
    expect(f'back after {took:.0f} s', took < BACK, True)
    await still_presses(w, kvm)
    return took


async def refused(w, trouble, words):
    """The router is there again after a restart, but for a while something is still wrong with it."""
    kvm, _ = await ready(w)
    seen = len(kvm.log)
    await gone(kvm)
    await asyncio.sleep(10)
    await kvm.router(trouble)
    await asyncio.sleep((90, 240)[w.number % 2])
    expect('no address yet', count(kvm, 'Wi-Fi link:', seen), 0)
    tries = count(kvm, words, seen)
    expect(f'"{words}"', tries > 0, True)
    took = await back(kvm)
    await still_presses(w, kvm)
    return f'{tries} tries in {(90, 240)[w.number % 2]} s, back after {took:.0f} s'

async def router_refuses(w):
    """The password is right, and the router does not take it."""
    return await refused(w, 'refuses', 'Joining Wi-Fi')

async def no_address(w):
    """The Mini joins and gets no address."""
    return await refused(w, 'gives no address', 'waiting for DHCP')


async def short_failures(w):
    """Five in a row, some shorter than the Mini needs to notice, some just long enough to interrupt its next try."""
    kvm, _ = await ready(w)
    seen, lengths = len(kvm.log), []
    for _ in range(5):
        lengths.append(w.random.uniform(2, 30))
        await kvm.router('away')
        await asyncio.sleep(lengths[-1])
        await kvm.router()
        await asyncio.sleep(w.random.uniform(1, 20))
    lost, start = count(kvm, 'Wi-Fi disconnected reason=200', seen), time.monotonic()
    while not count(kvm, 'Wi-Fi link:', max(number for number, (_, text) in enumerate(kvm.log) if 'Wi-Fi disconnected' in text)
                    if lost else 0):
        expect(f'back after {BACK} s', time.monotonic() - start < BACK, True)
        await asyncio.sleep(0.5)
    took = time.monotonic() - start
    await still_presses(w, kvm)
    return f'away for {", ".join(f"{one:.0f}" for one in lengths)} s, noticed {lost} times, back after {took:.0f} s'


async def dead_link(w):
    """The Mini is joined and hears the router's beacons, but nothing it sends or gets arrives, until it joins again. No
    message tells it so. The emulator does that by itself after a search on a connection at 2.4 GHz. A gateway that
    never answers a ping is no dead link."""
    case = w.note = ('nothing gets through', 'after a search', 'silent gateway', 'clients keep asking')[w.number % 4]
    w.pings = case != 'silent gateway'
    kvm, _ = await ready(w)
    seen = len(kvm.log)
    if case == 'silent gateway':
        await asyncio.sleep(2 * DEAD)
        expect('new joins', (count(kvm, 'Joining Wi-Fi', seen), count(kvm, 'Wi-Fi disconnected', seen)), (0, 0))
        await still_presses(w, kvm)
        return f'{case}: still connected after {2 * DEAD} s'
    if case == 'after a search':
        expect('band', 'error' in await asyncio.to_thread(kvm.call, 'setWifiBand', band='2.4ghz'), False)
        await kvm.online(seen, 120)
    await asyncio.sleep(30)  # the Mini notices only that a router no longer answers which has answered before
    seen, asked = len(kvm.log), []
    async def client():
        while True:
            try:
                await asyncio.to_thread(kvm.mcp, 'tools/list')
                asked.append(True)
            except (OSError, http.client.HTTPException):
                asked.append(False)
            await asyncio.sleep(1)
    if case == 'after a search':
        expect('search', 'error' in await asyncio.to_thread(kvm.call, 'scanWifiNetworks', refresh=True), False)
        await kvm.says('Wi-Fi scan done', seen, 60)
    else:
        await kvm.router('gives no address')
        if 'clients' in case:
            w.tasks += [asyncio.create_task(client()) for _ in range(4)]
    start = time.monotonic()
    await kvm.says('Wi-Fi disconnected', seen, DEAD)
    noticed = time.monotonic() - start
    if case == 'after a search':
        await kvm.online(seen, DEAD)
    else:
        await back(kvm)
    took = time.monotonic() - start
    expect(f'back after {took:.0f} s', took < DEAD, True)
    if 'clients' in case:
        expect(f'calls without an answer, of {len(asked)}', asked.count(False) > 0, True)
        await asyncio.sleep(5)
        expect('the last calls', asked[-3:], [True] * 3)
    await still_presses(w, kvm)
    return f'{case}: noticed after {noticed:.0f} s, back after {took:.0f} s'


# ---- 10: Wi-Fi and Bluetooth take turns --------------------------------------------
async def wifi_and_press(w):
    """The router goes away in a long press; or a search for networks runs when the press begins."""
    kvm, _ = await ready(w)
    during, ms = w.number % 2 == 0, (11000, 500)[w.number % 2]
    seen = len(kvm.log)
    if during:
        w.weather(loss=0.5)  # or the press could be over before the Mini notices, which takes about ten seconds
        expect('answer', await kvm.ask('PRESS power-long'), 'ok')
        await kvm.router('away')
        await kvm.says('press result=', seen, 200)
        w.weather()
        await asyncio.sleep(15)
        expect('router missed', count(kvm, 'Wi-Fi disconnected', seen) > 0, True)
    else:
        expect('search', 'error' in await asyncio.to_thread(kvm.call, 'scanWifiNetworks', refresh=True), False)
        await kvm.says('RPC Req [0x11e] received', seen, 20)
        await asyncio.sleep(w.random.uniform(0, 4))
        expect('answer', await kvm.ask('PRESS power-short'), 'ok')
        expect('the search still ran', count(kvm, 'Wi-Fi scan done', seen), 0)
        await kvm.says('press result=', seen, 200)
        # In the emulator nothing arrives any more after a search on a working connection, with JetKVM's own program too,
        # and often the radio chip never notices. So the router starts again, which it does notice.
        await kvm.router('away')
        await kvm.says('Wi-Fi disconnected', seen, 120)
    took = await back(kvm)
    expect('press', (await kvm.idle())['lastPress'], 'pressed')
    expect('presses', (await w.lengths())[0], [ms])
    expect('Wi-Fi searches and joins while the button used Bluetooth', clashes(kvm, seen), [])
    await still_presses(w, kvm, [ms])
    return f'router away in a long press, back after {took:.0f} s' if during else 'press in a search'


# ---- 11: the radio chip ---------------------------------------------------------------
async def driver_spins(w):
    """The driver of the radio chip reads without a pause and keeps a processor core to itself. The task that watches the
    chip does not run any more either, and only the one with the highest priority can restart the Mini."""
    kvm, _ = await ready(w, 'esp32p4')
    kvm.may_restart, kvm.may_say = 1, ('Task watchdog got triggered',)
    seen = len(kvm.log)
    # gdb sends the driver's task into a loop that LVGL has for its own errors: the instruction "j ." (0xa001)
    loop = '((long)&lv_obj_add_state + 2)'
    said = await kvm.p4.inside(f'printf "IS %x\\n", *(unsigned short *){loop}', 'break hosted_sdio_wait_slave_intr', 'continue',
                               f'set var $pc = {loop}', 'delete')
    expect(f'gdb: {said[-400:]}', 'IS a001' in said and 'hosted_sdio_wait_slave_intr' in said.partition('IS a001')[2], True)
    # after three minutes of its own clock; with a core that never rests, the emulator is slower than a real chip
    await kvm.says('nobody watches the radio chip any more', seen, 1000)
    await kvm.view(120)
    expect('press afterwards', await kvm.press(), 'pressed')
    expect('presses', (await w.lengths())[0], [500])
    return f'{count(kvm, "ESP-ROM", seen)} start by itself'


async def radio_chip_restarts(w):
    """Five times in a row, each time as soon as the Mini is back or before that."""
    kvm, _ = await ready(w)
    kvm.may_restart = 5  # the driver of the radio chip knows no other way
    seen = len(kvm.log)
    for _ in range(5):
        await kvm.radio_chip_off(1)
        await asyncio.sleep(w.random.uniform(1, 90))
    start = time.monotonic()
    await kvm.view(600)
    took = time.monotonic() - start
    expect('press afterwards', await kvm.press(), 'pressed')
    expect('presses', (await w.lengths())[0], [500])
    return f'{count(kvm, "ESP-ROM", seen)} starts of the Mini, back after {took:.0f} s'
