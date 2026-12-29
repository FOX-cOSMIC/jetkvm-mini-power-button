"""An AI agent restarts a crashed computer over MCP. Scenarios for real.py; the answers are those that
docs/plans/2026-12-28-agent-rescue.md lays down."""
import asyncio
import http.client
import re
import time

from chips import PRESS_MS, expect
from pairing import BUSY

STATUS = re.compile(r'presses=(?P<presses>\d+) state=(?P<state>idle|pressing|searching|pairing|no-button) '
                    r'last=(?P<last>pressed|not-pressed|unclear|refused|none) picture=(?P<picture>yes|no|unknown) usb=(?P<usb>[a-z-]+)'
                    r'(?: ago=(?P<ago>\d+|none))?(?: action=(?P<action>press|force_off|none))?')
SHORT, LONG = PRESS_MS['power-short'], PRESS_MS['power-long']


class Computer:
    """The computer on the relay, with the power button of a real one. It reacts when the button is let go, by the
    length that the board's own clock gives, so that a slow emulator does not turn a short press into a long one."""
    BOOT = 6.0  # s until it has started and sets up its USB devices

    def __init__(self, world, state='hangs'):
        self.board, self.kvm, self.state = world.boards[0], world.kvms[0], state
        self.did = []  # what happened to it, in order
        world.tasks.append(asyncio.create_task(self.live()))

    async def live(self):
        await self.kvm.plug(self.state != 'off')
        read, closed = 0, None
        while True:
            while read < len(self.board.log):
                _, text = self.board.log[read]
                read += 1
                if match := re.search(r'@RELAY (\d) (\d+)', text):
                    if match[1] == '1':
                        closed = int(match[2])
                    elif closed is not None:
                        await self.pressed(int(match[2]) - closed)
                        closed = None
            if self.state == 'starts' and time.monotonic() > self.ready:
                self.state = 'runs'
                await self.kvm.plug(True)
            if self.state == 'shuts down' and time.monotonic() > self.ready:
                await self.off('shut down')
            await asyncio.sleep(0.05)

    async def pressed(self, ms):
        if self.state == 'off':
            self.did.append('switched on')
            self.state, self.ready = 'starts', time.monotonic() + self.BOOT
        elif ms < 4000 and self.state == 'runs':  # its operating system hears of the press
            self.state, self.ready = 'shuts down', time.monotonic() + 3
        elif ms < 4000 and self.state == 'starts':  # nobody but the mainboard hears of it, which switches off at once
            await self.off('switched off while starting')
        if ms >= 4000:  # the mainboard does this alone, whatever the computer is doing, even if it was off before
            await self.off('forced off')

    async def off(self, how):
        self.did.append(how)
        self.state = 'off'
        await self.kvm.plug(False)


class Proxy:
    """Stands between the agent and the Mini, and passes everything on. It also puts in the name of the host that the
    Mini expects, so that any MCP client can use it. The next call of the tool `power` gets what `fault` says:
    'lose': the Mini does it, and the answer never arrives; 'twice': it is sent twice at the same time;
    'again': it is sent once more after the answer. After that, two of three calls get one of `faults`."""
    fault, faults = None, ()

    def __init__(self, world):
        self.kvm, self.random = world.kvms[0], world.random
        self.answers = []  # every one the Mini has given to `power`

    async def start(self):
        self.server = await asyncio.start_server(self.serve, '127.0.0.1', 0)
        self.kvm.door = self.server.sockets[0].getsockname()[1]
        return self

    def forward(self, method, path, headers, body):
        connection = http.client.HTTPConnection('127.0.0.1', self.kvm.web, timeout=60)
        try:
            connection.request(method, path, body, headers)
            answer = connection.getresponse()
            return answer.status, answer.reason, answer.getheader('Content-Type', 'text/plain'), answer.read()
        finally:
            connection.close()

    async def serve(self, reader, writer):
        try:
            method, path, _ = (await reader.readline()).decode().split()
            headers = {}
            while line := (await reader.readline()).decode().strip():
                name, _, value = line.partition(':')
                headers[name.title()] = value.strip()
            body = await reader.readexactly(int(headers.get('Content-Length', 0)))
            headers.update(Host='10.0.2.2', Connection='close')
            fault, power = None, re.search(rb'"name": ?"power"', body)
            if power:
                fault, self.fault = self.fault, None
                if self.faults and self.random.random() < 0.67:
                    fault = self.random.choice(self.faults)
            def ask(): return asyncio.to_thread(self.forward, method, path, headers, body)
            answers = await asyncio.gather(*(ask() for _ in range(2 if fault == 'twice' else 1)))
            if fault == 'again':
                answers.append(await ask())
            if power:
                self.answers += [content.decode() for *_, content in answers]
            if fault != 'lose':
                status, reason, kind, content = answers[-1]
                writer.write(f'HTTP/1.1 {status} {reason}\r\nContent-Type: {kind}\r\nContent-Length: {len(content)}\r\n'
                             'Connection: close\r\n\r\n'.encode() + content)
                await writer.drain()
        except (OSError, ValueError, asyncio.IncompleteReadError, http.client.HTTPException):
            pass  # the client sees a connection that ends without an answer
        finally:
            writer.close()


class Agent:
    """A script with the two tools that an AI agent has."""
    def __init__(self, kvm, role='control'):
        self.kvm, self.role, self.calls, self.busy = kvm, role, 0, 0
        self.usb = []  # what power_status said about it, in order
        self.thinks = lambda: 0  # s, before each press of a rescue

    async def ask(self, tool, **arguments):
        """Sends the same call again when no answer comes, as MCP clients do, or when the answer says so."""
        for _ in range(20):
            self.calls += 1
            try:
                ok, text = await self.kvm.tool(tool, self.role, **arguments)
                if ok or 'busy with other API calls' not in text:
                    return ok, text
                self.busy += 1
            except (OSError, http.client.HTTPException):
                pass
            await asyncio.sleep(1)
        raise TimeoutError(f'{tool}: no answer')

    async def status(self, **arguments):
        ok, text = await self.ask('power_status', **arguments)
        match = STATUS.match(text)
        expect(f'power_status: {text!r}', bool(ok and match and text.partition('\n')[2]), True)
        self.accepted(match)
        self.usb += [match['usb']] if self.usb[-1:] != [match['usb']] else []
        return dict(match.groupdict(), presses=int(match['presses']), text=text)

    def accepted(self, match):
        self.kvm.taps = max(self.kvm.taps, int(match['presses']))  # the Mini counts every press that it accepts

    async def power(self, action, presses):
        """('started' or 'nothing-pressed', the whole answer)"""
        ok, text = await self.ask('power', action=action, presses=presses)
        word, match = text.split(maxsplit=1)[0], STATUS.search(text)
        expect(f'power {action}: {text!r}', word in ('started', 'nothing-pressed') and bool(match), True)
        self.accepted(match)
        return word, text

    async def settled(self, patience=150):
        """Asks until the press is over."""
        end = time.monotonic() + patience
        while (view := await self.status())['state'] == 'pressing':
            if time.monotonic() > end:
                raise TimeoutError('the press never ends')
        return view

    async def press(self, action):
        """Reads the number, presses, waits for the result."""
        word, _ = await self.power(action, (await self.status())['presses'])
        expect('answer', word, 'started')
        return await self.settled()

    async def rescue(self):
        """The computer hangs: force it off, switch it on, and look each time whether that is what happened."""
        def on(view): return view['usb'] == 'configured'
        view, steps = await self.status(), []
        while on(view):
            steps.append('force_off')
            await asyncio.sleep(self.thinks())
            await self.power('force_off', view['presses'])
            view = await self.settled()
        while not on(view):
            steps.append('press')
            await asyncio.sleep(self.thinks())
            await self.power('press', view['presses'])
            view = await self.settled()
            end = time.monotonic() + 45  # it may be starting now, and another press would switch it off again
            while view['last'] in ('pressed', 'unclear') and not on(view) and time.monotonic() < end:
                await asyncio.sleep(1)
                view = await self.status()
        return steps


async def paired(w):
    """A Mini with its button, and an agent."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    w.proxy = await Proxy(w).start()
    return kvm, board, Agent(kvm)


# ---- 1: who may do what -----------------------------------------------------
async def mcp_roles(w):
    kvm, board, _ = await paired(w)
    for role in ('view', 'control', 'admin'):
        await asyncio.to_thread(kvm.mcp, 'initialize', role, protocolVersion='2025-06-18', capabilities={},
                                clientInfo=dict(name='test', version='1'))
        tools = {tool['name'] for tool in (await asyncio.to_thread(kvm.mcp, 'tools/list', role))['result']['tools']}
        expect(f'tools of {role}', {'power_status', 'power'} & tools, {'power_status'} | ({'power'} if role != 'view' else set()))
        view = await Agent(kvm, role).status()
        expect('nothing yet', (view['presses'], view['state'], view['last']), (0, 'idle', 'none'))
    ok, text = await kvm.tool('power', 'view', action='press', presses=0)
    expect(f'power with view: {text}', ok, False)
    def refused(method, role, **params):
        return kvm.call(method, role, **params).get('error', {}).get('code') == -32002
    for method, role, params, wanted in (
            ('getPowerButton', 'view', {}, False), ('getATXState', 'view', {}, False),
            ('setATXPowerAction', 'view', dict(action='power-short'), True),
            *((method, role, dict(params), True) for role in ('view', 'control')
              for method, params in (('searchPowerButton', {}), ('pairPowerButton', dict(id=board.id))))):
        expect(f'{method} with {role} is refused', await asyncio.to_thread(refused, method, role, **params), wanted)
    for role in ('control', 'admin'):
        answer = await asyncio.to_thread(kvm.call, 'setATXPowerAction', role, action='power-short')
        expect(f'press with {role} and without the number is refused', 'error' in answer, True)
    view = await kvm.view()
    expect('nothing accepted', (view['phase'], view['presses']), ('idle', 0))
    expect('nothing pressed', await w.lengths(), [[]])
    expect('press with control', 'error' in await asyncio.to_thread(
        kvm.call, 'setATXPowerAction', 'control', action='power-short', presses=0), False)
    kvm.taps += 1
    expect('its result', (await kvm.idle())['lastPress'], 'pressed')
    expect('presses', await w.lengths(), [[SHORT]])


# ---- 2 and 3: pressing, once ------------------------------------------------
async def mcp_press(w):
    kvm, _, agent = await paired(w)
    slowest = 0
    for number, action in enumerate(('press', 'force_off', 'press')):
        start = time.monotonic()
        word, text = await agent.power(action, number)
        slowest = max(slowest, time.monotonic() - start)
        expect('answer', (word, 'state=pressing' in text), ('started', True))
        view = await agent.settled()
        expect(action, (view['presses'], view['state'], view['last'], view['action']), (number + 1, 'idle', 'pressed', action))
    expect('presses', await w.lengths(), [[SHORT, LONG, SHORT]])
    expect(f'an answer after {slowest:.1f} s', slowest < 3, True)
    return slowest


async def mcp_repeated(w):
    """The same call twice at the same time, once more after the answer, and once more because the answer got lost."""
    kvm, _, agent = await paired(w)
    fault = w.note = ('twice', 'again', 'lose')[w.number % 3]
    done = []
    for action, ms in (('press', SHORT), ('force_off', LONG)):
        before, w.proxy.fault, w.proxy.answers = await agent.status(), fault, []
        await agent.power(action, before['presses'])
        view = await agent.settled()
        expect(action, (view['presses'], view['last']), (before['presses'] + 1, 'pressed'))
        done.append(ms)
        expect('presses', await w.lengths(), [done])
        answers = sorted('started' if 'started presses=' in text else 'nothing-pressed' if 'nothing-pressed presses=' in text
                         else text for text in w.proxy.answers)
        expect('answers', answers, ['nothing-pressed', 'started'])
    return fault


async def mcp_wait(w):
    """power_status with a number of seconds answers when something happens, or when they are over."""
    kvm, _, agent = await paired(w)
    async def waited(least, most, **arguments):
        start = time.monotonic()
        view = await agent.status(**arguments)
        took = time.monotonic() - start
        expect(f'{arguments} took {took:.1f} s, not {least} to {most}', least <= took <= most, True)
        return view
    await kvm.plug(True)
    while (view := await agent.status())['usb'] != 'configured':
        await asyncio.sleep(0.2)
    expect('no press yet', (view['ago'], view['action']), ('none', 'none'))
    await waited(0, 3, wait=0)
    await waited(18, 25, wait=20)
    async def computer_off():
        await asyncio.sleep(4)
        await kvm.plug(False)
    w.tasks.append(asyncio.create_task(computer_off()))
    expect('USB', (await waited(3, 15, wait=30))['usb'] != 'configured', True)
    await agent.power('press', 0)
    view = await waited(0, 25, wait=30)
    expect('after the press', (view['state'], view['last'], int(view['ago']) <= 2), ('idle', 'pressed', True))
    await asyncio.sleep(10)
    expect('10 s later', 8 <= int((await agent.status())['ago']) <= 16, True)
    for wrong in (-1, 31, 1.5, '20', True):
        ok, text = await agent.ask('power_status', wait=wrong)
        expect(f'wait={wrong!r}: {text!r}', ok, False)
    await w.restart(kvm)
    view = await agent.status()
    expect('after a restart', (view['presses'], view['last'], view['ago']), (1, 'pressed', 'none'))


# ---- 5: when nothing may be pressed ------------------------------------------
async def mcp_refused(w):
    await w.fill(1, 1)
    kvm, board, agent = w.kvms[0], w.boards[0], Agent(w.kvms[0])
    async def nothing(what, **arguments):
        _, text = await agent.ask('power', **arguments)
        expect(f'{what}: {text!r}', text.startswith('nothing-pressed ') and bool(text.partition('\n')[2]), True)
        return STATUS.search(text)
    expect('state without a button', (await agent.status())['state'], 'no-button')
    expect('state', (await nothing('without a button', action='press', presses=0))['state'], 'no-button')
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    expect('press', (await agent.press('press'))['last'], 'pressed')
    for action in ('press', 'force_off'):
        await nothing('without the number', action=action)
        for number in (None, '1', 1.5, True):
            await nothing(f'number {number!r}', action=action, presses=number)
        for number in (0, 2, -1):
            expect('result of the last press', (await nothing(f'number {number}', action=action, presses=number))['last'], 'pressed')
    expect('search', await kvm.ask('SEARCH'), 'ok')
    expect('state', (await agent.status())['state'], 'searching')
    expect('state', (await nothing('during a search', action='press', presses=1))['state'], 'searching')
    await kvm.idle(130)
    expect('presses', await w.lengths(), [[SHORT]])


# ---- 6: every result once ------------------------------------------------------
async def mcp_results(w):
    """The board has no power: not pressed. The board loses its power while it presses: unclear."""
    kvm, board, agent = await paired(w)
    said = []
    async def off():
        await board.power_off()
        board.log.append((time.monotonic(), '@OFF'))
    async def result(wanted, presses):
        view = await agent.settled()
        expect('result and presses', (view['last'], await w.lengths()), (wanted, presses))
        said.append(view['text'].partition('\n')[2])
    await off()
    await agent.power('press', 0)
    await result('not-pressed', [[]])
    await board.start()
    await agent.power('force_off', 1)
    while not board.busy():
        await asyncio.sleep(0.05)
    await asyncio.sleep(3)
    await off()
    await asyncio.sleep(1)
    await board.start()
    await result('unclear', [[-1]])
    await agent.power('press', 2)
    await result('pressed', [[-1, SHORT]])
    expect('different texts', len(set(said)), 3)


# ---- 7: the rescue ---------------------------------------------------------------
RESCUES = ('quiet', 'bad radio', 'lost answers', 'doubled calls', 'a person taps as well', 'everything')

async def rescued(w, kvm, agent, computer, case):
    """Lets the agent rescue the computer once, while something else goes wrong."""
    everything = case == 'everything'
    async def person():
        """Sees the same and does the same, over the HTTP API. A tap goes with the number that the person saw, so the Mini
        refuses it when the agent was faster, and the person looks again. The page has no number to send: it asks again
        before a tap when its view is older than 5 seconds, and sends nothing if somebody has pressed since. The phone test
        checks that."""
        for wanted, action in (('hangs', 'power-long'), ('off', 'power-short')):
            while computer.state != wanted:
                await asyncio.sleep(0.05)
            while computer.state == wanted:
                view = await kvm.view()
                if view['phase'] == 'idle' and computer.state == wanted:
                    await asyncio.sleep(w.random.choice((0, w.random.uniform(0, 3))))
                    taps.append(await kvm.ask(f'PRESS {action}', view['presses']))
    while (await agent.status())['usb'] != 'configured':
        await asyncio.sleep(0.2)
    w.weather(**(BUSY if everything or 'radio' in case else {}))
    w.proxy.faults = {'lost answers': ['lose'], 'doubled calls': ['twice', 'again'], 'everything': ['lose', 'twice', 'again']}.get(case, ())
    taps, start, somebody = [], time.monotonic(), None
    if everything or 'person' in case:
        agent.thinks = lambda: w.random.uniform(0, 4)  # or it would always be faster
        w.tasks.append(somebody := asyncio.create_task(person()))
    steps = await agent.rescue()
    expect('what happened to the computer', computer.did, ['forced off', 'switched on'])
    expect('the computer', computer.state, 'runs')
    if somebody:
        await asyncio.wait_for(somebody, 60)
    w.proxy.faults = ()
    w.weather()
    return (f'{case}: {time.monotonic() - start:.0f} s, {agent.calls} calls, {" ".join(steps)}, '
            f'USB {" ".join(agent.usb)}' + f', {len(taps)} taps, {taps.count("ok")} accepted' * bool(taps))


async def rescue(w):
    """The computer hangs. A script does what an AI agent should do, and it runs again after one long and one short press."""
    case = w.note = RESCUES[w.number % len(RESCUES)]
    kvm, _, agent = await paired(w)
    said = await rescued(w, kvm, agent, Computer(w), case)
    expect('presses', await w.lengths(), [[LONG, SHORT]])
    return said
