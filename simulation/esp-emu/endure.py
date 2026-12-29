"""What shows only after a long time or with much to do at once. Scenarios for real.py."""
import asyncio
import base64
import json
import os
import re
import ssl
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from statistics import median

import network
from chips import expect
from paths import WORK
from rescue import LONG, RESCUES, SHORT, Agent, Computer, paired, rescued
from seed import TOKENS

PRESSES = 60  # of endurance
ROUNDS = int(os.environ.get('PB_ROUNDS', 100))  # rescues of one KVM in a row
SECONDS = {'many_rescues': 45 * ROUNDS + 600, 'full_house': 900, 'fifty_days': 900}


def series(chip, line, name):
    return [int(re.search(rf' {name}=(\d+)', text)[1]) for _, text in chip.log if line in text]


def leaks(kvm, board, start=2):
    """Nothing may be lost for good. Counted from one of the first presses, when everything has been used once. Every
    packet on its way takes 1704 bytes for a moment, so the middle value of a row of presses counts."""
    said = []
    for chip, free in ((kvm, series(kvm, 'press result=', 'internal')), (board, series(board, 'press over', 'memory'))):
        row = max(10, len(free) // 7)
        lost = round(median(free[start:start + row]) - median(free[-row:]))
        expect(f'{chip.name} lost {lost} bytes, enough to matter', lost > 500, False)
        said.append(f'{chip.name} {free[start]} -> {free[-1]}, lost {lost}')
    return (f'free: {"; ".join(said)}; at the lowest {series(kvm, "press result=", "least")[-1]}, '
            f'stack left {min(series(kvm, "press result=", "stack"))}')


async def endurance(w):
    """Every press switches Bluetooth on and off again. The memory must be the same afterwards."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    for number in range(1, PRESSES + 1):
        expect(f'press {number}', await kvm.press(), 'pressed')
        expect('count', await w.pressed(), [number])
    return f'{PRESSES} presses, {leaks(kvm, board)}'


# ---- 13: one rescue after the other ------------------------------------------
async def many_rescues(w):
    """The computer hangs again as soon as it runs, and each time something else goes wrong meanwhile."""
    kvm, board, _ = await paired(w)
    computer = Computer(w)
    calls, start = 0, time.monotonic()
    for number in range(ROUNDS):
        w.note = f'rescue {number}'
        computer.state, agent = 'hangs', Agent(kvm)
        computer.did.clear()
        await rescued(w, kvm, agent, computer, RESCUES[(number + w.number) % len(RESCUES)])
        expect('presses', await w.lengths(), [[LONG, SHORT] * (number + 1)])
        expect('number of presses', (await agent.status())['presses'], 2 * (number + 1))
        calls += agent.calls
    expect('starts of the Mini and the board', (kvm.starts(), board.starts()), (1, 1))
    w.note = ''
    return f'{ROUNDS} rescues in {(time.monotonic() - start) / 60:.0f} min, {calls} calls, {leaks(kvm, board, start=20)}'


# ---- 12: a press while much else goes on ----------------------------------------
def fetch(kvm, path, port='tcp:80', body=None):
    scheme, context = ('https', ssl._create_unverified_context()) if port == 'tcp:443' else ('http', None)
    request = urllib.request.Request(f'{scheme}://127.0.0.1:{kvm.opened[port]}{path}', body and json.dumps(body).encode(), {
        'Host': '10.0.2.2', 'Origin': f'{scheme}://10.0.2.2', 'Content-Type': 'application/json',
        **({'Authorization': f'Bearer {TOKENS["control"]}'} if '/api/' in path else {})})
    try:
        with urllib.request.urlopen(request, timeout=40, context=context) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:
        return json.load(error)


async def full_house(w):
    """JetKVM's page in a real browser over HTTPS, a VPN, four MCP clients. Needs node, playwright-core in
    PB_WORK/node_modules and its browser, or another Chromium in PB_CHROMIUM. The emulator has no HDMI chip, so no picture; the VPN finds no other end."""
    ports = range(50000, 50010)
    w.opens = ('tcp:443', *(f'udp:{port}' for port in ports))
    vpn = w.note = ('WireGuard', 'Tailscale')[w.number % 2]
    kvm, _, agent = await paired(w)
    Computer(w, 'runs')
    async def call(method, **params):
        answer = await asyncio.to_thread(kvm.call, method, **params)
        expect(f'{method}: {answer}', 'error' in answer, False)
        return answer['result']
    samples, stacks, going = [], {}, True
    async def measure(when):
        stats = await asyncio.to_thread(fetch, kvm, '/webrtc/stats?details=1')
        samples.append((when, *(stats[f'internalHeap{name}'] for name in ('Free', 'Minimum', 'Largest')),
                        stats['psramFree'], stats['memoryBudget']['admissionDenials']))
        stacks.update({task['name']: (task['highWatermarkBytes'], task['configuredBytes']) for task in stats['taskStacks']})
        return stats
    await asyncio.to_thread(fetch, kvm, '/device/setup', body={'localAuthMode': 'noPassword'})
    floor = (await measure('at rest'))['memoryBudget']['internalHardFloor']
    await call('setNetworkSettings', settings=dict(await call('getNetworkSettings'), webrtc_udp_port_range=f'{ports[0]}-{ports[-1]}'))
    with tempfile.TemporaryDirectory(prefix='pb') as folder:
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=10.0.2.2', '-days', '3650',
                        '-keyout', f'{folder}/key', '-out', f'{folder}/certificate'], check=True, capture_output=True)
        certificate, key = (open(f'{folder}/{name}').read() for name in ('certificate', 'key'))
    await call('setTLSState', state=dict(mode='custom', certificate=certificate, privateKey=key))
    if vpn == 'WireGuard':
        secret, other = (base64.b64encode(os.urandom(32)).decode() for _ in range(2))
        await call('setWireguardSettings', settings=dict(
            enabled=True, private_key=secret, addresses=['10.9.0.2/32'], listen_port=51820, peers=[dict(
                public_key=other, endpoint='10.0.2.1:51820', allowed_ips=['10.9.0.0/24'], persistent_keepalive=5)]))
    else:
        await call('setTailscaleControlURL', controlURL='https://10.0.2.1:9')
        await call('setTailscaleConfig', enabled=True, authKey='tskey-auth-test')
    await asyncio.sleep(5)
    await measure('HTTPS and VPN')
    page = await asyncio.create_subprocess_exec(
        'node', f'{os.path.dirname(os.path.abspath(__file__))}/page.mjs', 'https://10.0.2.2/', json.dumps(kvm.opened),
        env=dict(os.environ, PB_WORK=WORK), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    states = []
    async def watch():
        async for line in page.stdout:
            states.append(line.decode().strip())
    async def client(port, tool):
        while going:
            answer = await asyncio.to_thread(fetch, kvm, '/api/mcp', port, dict(
                jsonrpc='2.0', id=1, method='tools/call', params=dict(name=tool, arguments={})))
            kind = f'{port} ' + ('answered' if 'result' in answer else answer['error']['message'][:16])
            asked[kind] = asked.get(kind, 0) + 1
    async def sample():
        while going:
            await measure(doing)
            await asyncio.sleep(0.5)
    asked, doing, others = {}, 'all of it', [asyncio.create_task(watch())]
    try:
        end = time.monotonic() + 60
        while states[-1:] != ['connected']:
            expect(f'the page in time: {states[-40:]}', page.returncode is None and time.monotonic() < end, True)
            await asyncio.sleep(0.5)
        others += [asyncio.create_task(job) for job in (
            sample(), *(client(port, 'power_status') for port in ('tcp:80', 'tcp:443') for _ in range(2)))]
        await asyncio.sleep(10)
        doing = 'a press too'
        for action in ('press', 'force_off', 'press'):
            expect(action, (await agent.press(action))['last'], 'pressed')
        doing = 'afterwards'
        for _ in range(2):  # the longest answers
            expect('answer', (await agent.power('press', 0))[0], 'nothing-pressed')
        await asyncio.sleep(5)
        connected = states[-1]
    finally:
        going = False
        if page.returncode is None:
            page.kill()
        await asyncio.wait(others, timeout=60)
    for job in others:
        job.result()
    expect('presses', await w.lengths(), [[SHORT, LONG, SHORT]])
    expect('the page at the end', connected, 'connected')
    free = {when: tuple(min(values) for values in zip(*(one[1:4] for one in samples if one[0] == when)))
            for when in dict.fromkeys(one[0] for one in samples)}
    expect(f'free internal memory {free}', min(one[1] for one in free.values()) > floor, True)
    expect('refused for want of memory', samples[-1][5], 0)
    tight = sorted(stacks.items(), key=lambda one: one[1][0])[:5]
    return (f'{vpn}: free, lowest, largest block: {free}; allowed from {floor}; PSRAM {min(one[4] for one in samples)}; answers {asked}, busy for the agent {agent.busy} times; '
            f'page connected in {states.count("connected")} of {len(states)} s; stack left of jk_api {stacks.get("jk_api")}, least {tight}')


# ---- 14: the counters of the clock overflow ---------------------------------------
async def fifty_days(w):
    """FreeRTOS counts ticks in 32 bits. The Mini and the relay board have 100 a second, so that the milliseconds made of
    them overflow after 50 days and the ticks after 497; the radio chip has 1000 a second. Here that happens 100 s after
    the start, while the KVM does nothing, searches, presses or is without its Wi-Fi."""
    doing = ('nothing', 'searching', 'pressing', 'without Wi-Fi')[w.number % 4]
    days, full = ((50, 2 ** 32 // 10), (497, 2 ** 32))[w.number // 4 % 2]
    w.note = f'{doing}, {days} days'
    w.first_tick = {'esp32p4': full - 100 * 100, 'esp32c6': full - 100 * 100, 'esp32c5': 2 ** 32 - 100 * 1000}
    kvm, board = await network.ready(w)
    agent = Agent(kvm)
    chips = {'Mini': (kvm, r'[IWE] \((\d+)\)'), 'radio chip': (kvm, r'C5: [IWE] \((\d+)\)'), 'board': (board, r'[IWE] \((\d+)\)')}
    def overflow(name):
        """When, by this computer's clock; the milliseconds in the chip's log say it."""
        chip, words = chips[name]
        times = [(at, int(match[1])) for at, text in chip.log if (match := re.match(words, text))]
        last = max(number for number, (_, ms) in enumerate(times) if ms > 2 ** 31)
        at, ms = times[last]
        return at + (2 ** 32 - ms) / 1000
    async def until(moment):
        while moment() > time.monotonic():
            await agent.status()
            await asyncio.sleep(0.5)
    presses = []
    first = lambda: min(map(overflow, chips)) - {'nothing': 5, 'searching': 3, 'pressing': 9, 'without Wi-Fi': 15}[doing]
    expect('time enough', first() > time.monotonic(), True)
    await until(first)
    began = time.monotonic()
    if doing == 'searching':
        expect('answer', await kvm.ask('SEARCH'), 'ok')
        view = await kvm.idle(130)
        expect('found', board.id in [one['id'] for one in view['found']], True)
    elif doing == 'pressing':
        while not presses or max(map(overflow, chips)) > time.monotonic():
            expect('press', (await agent.press('force_off'))['last'], 'pressed')
            presses.append(LONG)
    elif doing == 'without Wi-Fi':
        await network.gone(kvm)
        await asyncio.sleep(max(0, max(map(overflow, chips)) + 10 - time.monotonic()))
        await network.back(kvm)
    else:
        await until(lambda: max(map(overflow, chips)) + 10)
    ended = time.monotonic()
    spans = [(began, ended)]
    if doing == 'pressing':  # with the relay closed
        closed, opened = ([at for at, text in board.log if f'@RELAY {level}' in text and at > began] for level in (1, 0))
        spans = list(zip(closed, opened))
    during = [name for name in chips if any(start < overflow(name) < end for start, end in spans)]
    expect(f'overflowed meanwhile: {during}', len(during) >= (1 if doing == 'pressing' else 3), True)
    await until(lambda: max(map(overflow, chips)))
    await network.still_presses(w, kvm, presses)
    expect('seconds since', int((await agent.status())['ago'] or 0) < 30, True)
    expect('a search', await kvm.ask('SEARCH'), 'ok')
    expect('found', board.id in [one['id'] for one in (await kvm.idle(130))['found']], True)
    for chip in (kvm.p4, kvm.c5, board.processes[0]):
        said = await chip.inside('printf "IS %u %u\\n", xTickCount, xNumOfOverflows')
        ticks, overflows = map(int, re.search(r'IS (\d+) (\d+)', said).groups())
        over = ticks > full if days == 50 and chip is not kvm.c5 else overflows == 1
        expect(f'{chip.chip} is past it with {ticks} ticks and {overflows} overflows', over, True)
    return f'{w.note}: meanwhile on {", ".join(during)}'
