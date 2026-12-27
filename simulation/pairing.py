"""The first connection between a KVM and its button, with everything that can go wrong.

usage: pairing.py <scenario> <trials> [trials at the same time] [first number]
The number of a trial decides which case it tries. PB_KVM / PB_BOARD name other
firmware images, for deliberately broken ones.
"""
import asyncio
import collections
import os
import random
import struct
import sys
import time
import traceback

from bumble import hci
from bumble.core import AdvertisingData, ProtocolError, UUID
from bumble.device import Device, Peer
from bumble.gatt import Characteristic, CharacteristicValue, Service
from bumble.host import Host

from chips import (PRESS_MS, SLACK_MS, Chip, Kvm, Loss, VirtualChip, emulator_stopped, excusable, expect, relay_presses)
from paths import RUN
from radio import Radio

KVM_IMAGE, BOARD_IMAGE = os.environ.get('PB_KVM', f'{RUN}/kvm.bin'), os.environ.get('PB_BOARD', f'{RUN}/board.bin')
PREFIX = ''  # of the logs of failed trials
SECONDS = {}  # for scenarios that need longer than 8 minutes
ROUNDS = 10  # of many_times
BUSY = dict(loss=0.50, pauses=(3.0, 0.4))
POOR = dict(loss=0.70, pauses=(3.0, 0.4))  # an answer needs two packets: only every eleventh question gets one at once


class Bot:
    """A SwitchBot Bot as pySwitchbot, SwitchBot's own description and published logs show it: it answers
    after 0.1 s, before the arm moves, and as long as the arm is on its way it refuses the next press.
    That it shows itself once a second (Bumble's default) is a guess; no source says how often it does."""
    OK, BUSY = b'\x01\xff\x00', b'\x03\xff\x00'
    # what a Bot may do differently, see finger_odd
    says = OK            # its answer to the next press, None: it stays silent
    to_hold = OK         # its answer to a new hold time
    after = 0.1          # s until it answers
    keeps_hold = False   # says ok to the next hold time and keeps the old one
    tells_hold = True    # its state has the hold time
    echo = None          # s after which it says "ok" to a new hold time once more
    talks_twice = False  # sends its state twice
    lets_go = False      # the arm goes up when the connection ends
    hang_ups = 0         # so often it ends the connection while the KVM looks for its service

    def __init__(self, radio, number, public=False, switch_mode=False, password=False, battery=87, old_id=False):
        self.id = f'E0:00:00:00:00:3{number}'
        self.presses = []    # ms from arm down to arm up, None while it is down
        self.arm = None      # the task that moves it
        self.hold = 0        # s, stays until somebody changes it
        self.switch_mode, self.password, self.battery = switch_mode, password, battery
        kind = hci.AddressType.PUBLIC_DEVICE if public else hci.AddressType.RANDOM_DEVICE
        self.own = hci.OwnAddressType.PUBLIC if public else hci.OwnAddressType.RANDOM
        host = Host()
        host.controller = self.controller = VirtualChip(f'bot{number}', link=radio, public_address=self.id if public else None)
        self.device = Device('Bot', address=hci.Address(self.id, kind), host=host)
        self.reply = Characteristic('cba20003-224d-11e6-9fb8-0002a5d5c51b',
                                    Characteristic.Properties.NOTIFY, Characteristic.READABLE, b'')
        command = Characteristic('cba20002-224d-11e6-9fb8-0002a5d5c51b',
                                 Characteristic.Properties.WRITE, Characteristic.WRITEABLE,
                                 CharacteristicValue(write=self.on_write))
        self.device.add_service(Service('cba20d00-224d-11e6-9fb8-0002a5d5c51b', [command, self.reply]))
        self.serve, self.device.gatt_server.on_gatt_pdu = self.device.gatt_server.on_gatt_pdu, self.on_gatt_pdu
        self.adv = bytes(AdvertisingData([
            (AdvertisingData.FLAGS, b'\x05'),
            (AdvertisingData.MANUFACTURER_SPECIFIC_DATA, struct.pack('<H', 0x0059 if old_id else 0x0969)
             + bytes.fromhex(self.id.replace(':', '')) + b'\x01\x0c')]))
        uuid = 0x0D00 if old_id else 0xFD3D
        self.response = bytes(AdvertisingData([(AdvertisingData.SERVICE_DATA_16_BIT_UUID, struct.pack(
            '<HBBBB', uuid, 0x48 | (0x80 if password else 0), 0x80 if switch_mode else 0x40, battery, 0)[:5 if old_id else 6])]))

    async def start(self):
        await self.device.power_on()
        await self.advertise()

    async def advertise(self):
        await self.device.start_advertising(auto_restart=True, own_address_type=self.own,
                                            advertising_data=self.adv, scan_response_data=self.response)

    def on_gatt_pdu(self, connection, pdu):
        if self.hang_ups and pdu.op_code == 0x06:  # "find by type value": the first question of every connection
            self.hang_ups -= 1
            asyncio.get_running_loop().create_task(connection.disconnect())
        else:
            self.serve(connection, pdu)

    def on_write(self, connection, value):
        asyncio.get_running_loop().create_task(self.answer(self.obey(value), 2 if self.talks_twice and value[1:2] == b'\x02' else 1))

    async def answer(self, answer, times):
        await asyncio.sleep(self.after)
        for _ in range(times if answer is not None else 0):
            await self.device.notify_subscribers(self.reply, answer)

    def obey(self, value):
        if self.password:
            return b'\x07'
        if value[:2] == b'\x57\x02':
            state = bytes([1, self.battery, 66, 100, 0, 0, 0, 161, 0, 0x10 if self.switch_mode else 0, self.hold, 0, 0])
            return state if self.tells_hold else state[:10]
        if value[:3] == b'\x57\x03\x64':
            self.switch_mode = value[3] != 0
        elif value[:3] == b'\x57\x0f\x08':
            self.hold, self.keeps_hold = self.hold if self.keeps_hold else value[3], False
            if self.echo:
                asyncio.get_running_loop().call_later(self.echo, lambda: asyncio.ensure_future(self.answer(self.OK, 1)))
            return self.to_hold
        elif value[:2] == b'\x57\x01':
            if self.busy():
                return self.BUSY
            if self.battery < 5:
                return b'\x06'
            self.press(self.hold)
            said, self.says = self.says, self.OK
            return b'\x05\x48\xc0' if self.switch_mode else said  # says no and moves all the same
        return self.OK

    def busy(self):
        return self.arm is not None and not self.arm.done()

    def press(self, hold):
        self.arm = asyncio.get_running_loop().create_task(self.move(max(hold, 0.5)))

    async def move(self, hold):
        await asyncio.sleep(0.2)
        down = time.monotonic()
        self.presses.append(None)
        while (left := down + hold - time.monotonic()) > 0 and not (self.lets_go and hold > 0.5 and not self.device.connections):
            await asyncio.sleep(min(left, 0.05))
        self.presses[-1] = round(min(time.monotonic() - down, hold) * 1000)  # a busy computer may wake us late
        await asyncio.sleep(0.5)


class NotThere(Exception):
    """The case with this number does not exist, for example the 30th of 24 packets."""


class World:
    """One room: KVMs, relay boards and fingers that all hear each other."""
    def __init__(self, name, trial):
        self.name, self.number, self.radio = f'{name}{trial}', trial, Radio(f'{name}{trial}')
        self.random = random.Random(f'{name}{trial}w')
        self.kvms, self.boards, self.bots, self.tasks = [], [], [], []
        self.note = ''  # what this trial tried, for its error message

    async def fill(self, kvms=1, boards=0, bots=()):
        self.kvms = [Kvm(f'kvm{n}', KVM_IMAGE, self.radio, f'D0:00:00:00:00:1{n}') for n in range(kvms)]
        self.boards = [Chip(f'board{n}', BOARD_IMAGE, self.radio, f'D0:00:00:00:00:2{n}') for n in range(boards)]
        for board in self.boards:
            board.id = board.address
        self.bots = [Bot(self.radio, n, **options) for n, options in enumerate(bots)]
        await asyncio.gather(*(item.start() for item in (*self.kvms, *self.boards, *self.bots)))
        return self

    def weather(self, loss=0.02, pauses=None):
        self.radio.loss, self.radio.pauses = loss, pauses

    async def restart(self, chip, off=1.0):
        await chip.power_off()
        chip.log.append((time.monotonic(), '@OFF'))
        while not chip.lines.empty():
            chip.lines.get_nowait()
        await asyncio.sleep(off)
        await chip.start()

    async def lengths(self):
        """Every press of every button in ms, rounded to a length that a button may have, as soon as all are at rest."""
        end = time.monotonic() + PRESS_MS['power-long'] / 1000 + 2
        while time.monotonic() < end and any(button.busy() for button in (*self.boards, *self.bots)):
            await asyncio.sleep(0.05)
        def rounded(ms):
            return next((wanted for wanted in PRESS_MS.values() if ms is not None and abs(ms - wanted) <= SLACK_MS), ms)
        return [[rounded(ms) for ms in one] for one in (*map(relay_presses, self.boards), *(b.presses for b in self.bots))]

    async def pressed(self):
        """How often each button was pressed; all presses here are short ones."""
        lengths = await self.lengths()
        for length in sum(lengths, []):
            expect('press length', length, PRESS_MS['power-short'])
        return [len(one) for one in lengths]

    def trouble(self):
        return ', '.join(filter(None, (chip.trouble() for chip in (*self.kvms, *self.boards))))

    async def close(self):
        for task in self.tasks:
            task.cancel()
        for chip in (*self.kvms, *self.boards):
            await chip.close()


def honest(said, presses):
    """What the KVM says must fit to what the button did. "unclear" is allowed for no press and for one."""
    allowed = {'pressed': (1,), 'unclear': (0, 1)}.get(said, (0,))
    expect(f'"{said}" with {presses} presses', presses in allowed, True)


# ---- 1 and 2: pair, then press -------------------------------------------
async def pair_and_press(w, weather, bot=None):
    await w.fill(1, 0 if bot is not None else 1, [bot] if bot is not None else [])
    w.weather(**weather)
    kvm, board = w.kvms[0], w.boards[0] if w.boards else None
    start = time.monotonic()
    setup = await kvm.pair((board or w.bots[0]).id, board)
    seconds = time.monotonic() - start
    if setup in ('not-found', 'not-ready', 'not-reached') and weather['loss'] >= 0.5:
        w.weather()  # nothing may be left half done
        expect('nothing remembered', (await kvm.view())['button'], None)
        expect('second pairing', await kvm.pair((board or w.bots[0]).id, board), 'paired')
        expect('press', await kvm.press(), 'pressed')
        expect('count', await w.pressed(), [1])
        return f'first {setup}, second try good'
    expect('pairing', setup, 'paired')
    expect('pressed while pairing', await w.pressed(), [0])
    w.weather()
    await asyncio.sleep(0.5)
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1])
    return seconds

async def pair_only(w):
    """The bare search and pairing, for many repeats."""
    await w.fill(1, 1)
    start = time.monotonic()
    expect('pairing', await w.kvms[0].pair(w.boards[0].id, w.boards[0]), 'paired')
    return time.monotonic() - start

async def relay_quiet(w): return await pair_and_press(w, dict(loss=0.02))
async def relay_busy(w): return await pair_and_press(w, BUSY)
async def relay_poor(w): return await pair_and_press(w, POOR)
async def relay_long(w):
    """Force off, and the link breaks in the middle."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    pressing = asyncio.create_task(kvm.press('power-long'))
    while not any('@RELAY 1' in text for _, text in board.log) and not pressing.done():
        await asyncio.sleep(0.05)
    w.radio.silence(6.0)
    expect('press', await pressing, 'pressed')
    expect('press length', await w.lengths(), [[PRESS_MS['power-long']]])

async def finger_random(w): return await pair_and_press(w, BUSY, dict())
async def finger_public(w): return await pair_and_press(w, BUSY, dict(public=True))
async def finger_old_id(w): return await pair_and_press(w, dict(loss=0.05), dict(old_id=True))


# ---- 3: the link dies at the worst moment ---------------------------------
def cut(w, at):
    """at: 'key' or 'check'. The board has the packet, the KVM never hears the answer."""
    state = {'key': False, 'done': False}
    def on_data(data):
        att = data[4:]
        if att[:1] != b'\x12' or state['done']:
            return
        is_key = len(att) == 19
        is_check = len(att) == 23 and att[4] == 3 and state['key']
        state['key'] |= is_key
        if (at == 'key' and is_key) or (at == 'check' and is_check):
            state['done'] = True
            w.radio.silence(6.0)
    w.radio.on_central_data = on_data
    return state

async def cut_at(w, at):
    await w.fill(1, 1)
    w.weather(0.10)
    state = cut(w, at)
    expect('pairing', await w.kvms[0].pair(w.boards[0].id, w.boards[0]), 'paired')
    expect('cut happened', state['done'], True)
    w.radio.on_central_data = None
    expect('press', await w.kvms[0].press(), 'pressed')
    expect('count', await w.pressed(), [1])
    return w.kvms[0].report('pair')['links']

async def cut_at_key(w): return await cut_at(w, 'key')
async def cut_at_proof(w): return await cut_at(w, 'check')

async def pair_again(w):
    """The same board again, and the board's yes gets lost until the KVM gives up:
    the button that worked must still work, without anybody at the board."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    state = {'check': False, 'lost': False}
    def to_board(data):
        att = data[4:]
        state['check'] = att[:1] == b'\x12' and len(att) == 23 and att[4] == 3
    def to_kvm(data):
        if state['check'] and data[4:5] == b'\x13' and not state['lost']:
            state['lost'] = True
            w.radio.silence(60.0)
        return state['lost'] and time.monotonic() < w.radio.silent_until
    w.radio.on_central_data, w.radio.on_peripheral_data = to_board, to_kvm
    expect('no answer', await kvm.pair(board.id, board), 'not-reached')
    expect('yes of the board was lost', state['lost'], True)
    w.radio.on_central_data = w.radio.on_peripheral_data = None
    w.radio.silent_until = 0.0
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1])


# ---- 4 and 5: power failures ----------------------------------------------
async def power_after(w):
    await w.fill(1, 1)
    w.weather(0.10)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    await w.restart(kvm)
    expect('KVM still knows the button', (await kvm.view())['button'], {'id': board.id, 'kind': 'relay', 'battery': -1})
    expect('press after the KVM lost power', await kvm.press(), 'pressed')
    await w.restart(board)
    expect('press after the board lost power', await kvm.press(), 'pressed')
    await asyncio.gather(w.restart(kvm), w.restart(board))
    expect('press after a power cut', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [3])
    await w.restart(kvm)
    view = await kvm.view()
    expect('result after a restart', (view['presses'], view['lastPress']), (3, 'pressed'))

async def power_during(w):
    await w.fill(1, 1)
    w.weather(0.30)
    kvm, board = w.kvms[0], w.boards[0]
    victim = w.random.choice([kvm, board])
    pairing = asyncio.create_task(kvm.pair(board.id, board))
    await kvm.until(lambda v: v['phase'] == 'pairing' or v['lastSetup'], 60)
    await asyncio.sleep(w.random.uniform(0.0, 3.0))
    if victim is kvm:
        pairing.cancel()
    await w.restart(victim)
    first = None if victim is kvm else await pairing
    knows = (await kvm.view())['button'] is not None
    result = await kvm.press() if knows else 'none'
    if first == 'paired' or knows:  # the KVM may know a button only after the board has said yes
        expect('press after "paired"', result, 'pressed')
    if result != 'pressed':  # do what the panel says: once more, with the button held
        expect('no press', await w.pressed(), [0])
        expect(f'second pairing after {first}/{result}', await kvm.pair(board.id, board), 'paired')
        expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1])
    return f"{victim.name[:-1]}: {'good at once' if result == 'pressed' else 'second try'}"


async def power_exact(w):
    """The power fails at the moments that matter: key, proof, the board's yes."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    victim, moment = (kvm, board)[w.number % 2], ('key', 'proof', 'yes')[w.number // 2 % 3]
    hit = asyncio.Event()
    def to_board(data):
        att = data[4:]
        if att[:1] == b'\x12' and ((moment == 'key' and len(att) == 19) or
                                   (moment == 'proof' and len(att) == 23 and to_board.key)):
            hit.set()
        to_board.key |= len(att) == 19
    to_board.key = False
    w.radio.on_central_data = to_board
    async def watch():
        while not any('@WINDOW 2' in text for _, text in board.log):
            await asyncio.sleep(0.002)
        hit.set()
    if moment == 'yes':
        w.tasks.append(asyncio.create_task(watch()))
    pairing = asyncio.create_task(kvm.pair(board.id, board))
    await asyncio.wait_for(hit.wait(), 60)
    if victim is kvm:
        pairing.cancel()
    await w.restart(victim)
    w.radio.on_central_data = None
    first = None if victim is kvm else await pairing
    knows = (await kvm.view())['button'] is not None
    result = await kvm.press() if knows else 'none'
    if first == 'paired' or knows:
        expect('press after "paired"', result, 'pressed')
    if result != 'pressed':
        expect(f'second pairing after {first}/{result}', await kvm.pair(board.id, board), 'paired')
        expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1])
    return f"{victim.name[:-1]} at {moment}: {'good at once' if result == 'pressed' else 'second try'}"


def is_press(data):
    """A write that makes a button move: signed for the relay board, 57 01 for the finger."""
    att = data[4:]
    return att[:1] == b'\x12' and (len(att) == 23 and att[4] in (1, 2) or att[3:5] == b'\x57\x01')

async def kvm_power_cut(w):
    """The KVM loses power during a press: it has the answer after which it would send the command,
    or has just sent it, or the button is held down. Nobody may believe that nothing happened."""
    finger, moment = w.number % 2 == 1, ('before', 'sent', 'held')[w.number // 2 % 3]
    await w.fill(1, 0 if finger else 1, [dict()] if finger else [])
    kvm, button = w.kvms[0], (w.boards + w.bots)[0]
    action = 'power-long' if moment == 'held' else 'power-short'
    expect('pairing', await kvm.pair(button.id, None if finger else button), 'paired')
    now = asyncio.Event()
    def to_button(data):
        if is_press(data) and moment != 'before':
            now.set()
    def to_kvm(data):  # the board's state, or the finger's with the hold time: the last answer before the command
        if moment == 'before' and data[4:5] == (b'\x1b' if finger else b'\x0b') and len(data) > 16:
            now.set()
        return now.is_set() and moment == 'before'
    w.radio.on_central_data, w.radio.on_peripheral_data = to_button, to_kvm
    pressing = asyncio.create_task(kvm.press(action))
    await asyncio.wait_for(now.wait(), 40)
    if moment == 'held':
        await asyncio.sleep(w.random.uniform(0.5, 9))
        expect('button is held down', button.busy(), True)
    pressing.cancel()
    await w.restart(kvm)
    w.radio.on_central_data = w.radio.on_peripheral_data = None
    # after "sent", the button's answer may have been faster than the power cut
    allowed = ('unclear', 'pressed') if kvm.report('press').get('result') == 0 else ('unclear',)
    view = await kvm.view()
    expect('after the restart', (view['phase'], view['presses']), ('idle', 1))
    expect(f'"{view["lastPress"]}" after the restart', view['lastPress'] in allowed, True)
    expect('next press', await kvm.press(), 'pressed')
    expect('presses', await w.lengths(), [{'before': [], 'sent': [500], 'held': [PRESS_MS['power-long']]}[moment] + [500]])
    return f"{'finger' if finger else 'relay'}, {moment}"

# where the power fails: in which program, before it runs what; what the KVM must say; what the relay did
CLOSED, DONE = 1, 2  # PB_STATE_PRESSING and PB_STATE_DONE
STORAGE = {
    'press number not stored': ('board', f'pb_board.c:save if s_status.state == {CLOSED}', 'pressed', [500]),
    'stored, relay still open': ('board', 'relay_set if on', 'unclear', []),
    'relay about to open': ('board', 'relay_set if !on', 'unclear', [-1]),
    'relay open, not noted': ('board', f'pb_board.c:save if s_status.state == {DONE}', 'unclear', [500]),
    'board has no key yet': ('board', 'take_new_key', None, []),
    'board has the key, no answer': ('board', 'close_window', None, []),
    'KVM has not stored its button': ('kvm', 'save_target if name[0] == 116', None, []),  # "target", not "pending"
}

async def power_at_storage(w):
    """The power fails between two steps that decide what a device still knows afterwards."""
    moment, (victim, place, said, relay) = list(STORAGE.items())[w.number % len(STORAGE)]
    w.note = moment
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    chip = kvm if victim == 'kvm' else board
    if said:
        expect('pairing', await kvm.pair(board.id, board), 'paired')
    failed = await chip.fail_at(place)
    job = asyncio.create_task(kvm.press() if said else kvm.pair(board.id, board))
    await asyncio.wait_for(failed, 60)
    if chip is kvm:
        job.cancel()
    await w.restart(chip)
    if said:
        expect('press', await job, said)
    elif chip is kvm or await job != 'paired':  # do what the panel says: once more
        expect('second pairing', await kvm.pair(board.id, board), 'paired')
    expect('relay', (await w.lengths())[0], relay)
    expect('next press', await kvm.press(), 'pressed')
    expect('relay', (await w.lengths())[0], relay + [500])
    return moment


# ---- 6, 7 and 11: whose button is it --------------------------------------
async def window_closed(w):
    await w.fill(2, 1)
    mine, other, board = *w.kvms, w.boards[0]
    expect('pairing', await mine.pair(board.id, board), 'paired')
    expect('without the button on the board', await other.pair(board.id), 'hold-button')
    expect('other KVM knows nothing', (await other.view())['button'], None)
    expect('own press', await mine.press(), 'pressed')
    expect('count', await w.pressed(), [1])

async def pair_new_fails(w):
    """Pairing again fails half way: the working button must stay."""
    await w.fill(1, 2)
    kvm, old, new = w.kvms[0], *w.boards
    expect('pairing', await kvm.pair(old.id, old), 'paired')
    expect('new board without its button', await kvm.pair(new.id), 'hold-button')
    expect('old button stays', (await kvm.view())['button']['id'], old.id)
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1, 0])

async def take_back(w):
    """Another button replaces the relay board, perhaps by a wrong tap from far away: the board
    is still offered, and works again without anybody at its button."""
    await w.fill(1, 2, [dict()])
    kvm, board, second, bot = w.kvms[0], *w.boards, w.bots[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    expect('press', await kvm.press(), 'pressed')
    if w.number // 2 % 2:
        expect('second board instead', await kvm.pair(second.id, second), 'paired')
    else:  # after a try that failed
        expect('second board without its button', await kvm.pair(second.id), 'hold-button')
        expect('finger instead', await kvm.pair(bot.id), 'paired')
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1, 1, 0] if w.number // 2 % 2 else [1, 0, 1])
    if w.number % 2:
        await w.restart(kvm)
    expect('window of the board', board.open(), False)
    expect('search', await kvm.ask('SEARCH'), 'ok')
    view = await kvm.until(lambda v: v['phase'] == 'idle' or kvm.listed(v, board.id), 30)
    expect('board in the list', (kvm.listed(view, board.id) or {}).get('state'), 'ready')
    expect('board again', await kvm.tap(board.id), 'paired')
    expect('press', await kvm.press(), 'pressed')
    expect('count', (await w.pressed())[0], 2)

async def double_tap(w):
    """Two phones at once: the second tap is refused and does not count."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    expect('first', await kvm.ask('PRESS power-short'), 'ok')
    expect('second', await kvm.press('power-long'), 'Busy')
    expect('search', await kvm.ask('SEARCH'), 'Busy')
    view = await kvm.idle()
    expect('result', (view['presses'], view['lastPress']), (1, 'pressed'))
    expect('count', await w.pressed(), [1])

async def new_kvm(w):
    await w.fill(2, 1)
    first, second, board = *w.kvms, w.boards[0]
    expect('first', await first.pair(board.id, board), 'paired')
    expect('second', await second.pair(board.id, board), 'paired')
    expect('old KVM', await first.press(), 'refused')
    expect('nothing pressed', await w.pressed(), [0])
    expect('new KVM', await second.press(), 'pressed')
    expect('first again', await first.pair(board.id, board), 'paired')
    expect('first presses', await first.press(), 'pressed')
    expect('count', await w.pressed(), [2])

async def crowd(w):
    """Two KVMs, two boards, two fingers, all at once."""
    await w.fill(2, 2, [dict(), dict(public=True)])
    w.weather(0.30)
    choice = [w.random.randrange(4), 0]  # which of the four buttons belongs to which KVM
    choice[1] = (choice[0] + 1 + w.random.randrange(3)) % 4
    buttons = [*w.boards, *w.bots]
    async def one(n):
        button = buttons[choice[n]]
        expect(f'pairing {n}', await w.kvms[n].pair(button.id, button if button in w.boards else None), 'paired')
    await asyncio.gather(one(0), one(1))
    counted = [0, 0, 0, 0]
    for who in ((0,), (1,), (0, 1), (0, 1)):
        for n, result in zip(who, await asyncio.gather(*(w.kvms[n].press() for n in who))):
            expect(f'press {n}', result, 'pressed')
            counted[choice[n]] += 1
        expect('count', await w.pressed(), counted)
        await asyncio.sleep(1.0)
    return '+'.join(sorted('Relay' if c < 2 else 'Finger' for c in choice))


# ---- 8: other people's devices --------------------------------------------
async def neighbours(w):
    await w.fill(1, 1, [dict()])
    w.weather(0.30)
    w.tasks.append(asyncio.create_task(w.radio.neighbours(30)))
    w.radio.strength = {('kvm0', 'board0'): -48, ('kvm0', 'bot0'): -83}
    kvm, board = w.kvms[0], w.boards[0]
    expect('search', await kvm.ask('SEARCH'), 'ok')
    view = await kvm.until(lambda v: len(v['found']) >= 2, 60)
    await asyncio.sleep(3)
    found = {f['id']: f for f in (await kvm.view())['found']}
    expect('list', set(found), {board.id, w.bots[0].id})
    for button, strength in ((board, -48), (w.bots[0], -83)):
        expect('signal is right', abs(found[button.id]['rssi'] - strength) <= 4, True)
    board.hold()
    expect('board ready', kvm.listed(await kvm.until(lambda v: kvm.listed(v, board.id)['state'] == 'ready', 30), board.id)['state'], 'ready')
    expect('pairing', await kvm.pair(board.id, search=False), 'paired')
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1, 0])


# ---- 9: strangers -----------------------------------------------------------
SERVICE, COMMAND, STATUS, KEY = (UUID(f'7a5b000{n}-6c1e-4f0a-9d5e-2f6b1c0d3e4f') for n in (1, 2, 3, 4))

class Stranger:
    async def start(self, radio, board, number=9):
        chip = VirtualChip('stranger', link=radio, public_address=f'D0:00:00:00:00:9{number}')
        host = Host()
        host.controller = chip
        self.device = Device('Stranger', address=hci.Address(f'D0:00:00:00:00:9{number}', hci.AddressType.PUBLIC_DEVICE), host=host)
        await self.device.power_on()
        self.board = board
        return self

    async def connect(self):
        """Tries again when its own request to connect gets lost on the air."""
        for left in (2, 1, 0):
            try:
                return await self._connect()
            except asyncio.CancelledError:  # Bumble's word for a link that died meanwhile
                if asyncio.current_task().cancelling():
                    raise
                if not left:
                    raise ConnectionError('the link of the stranger broke') from None

    async def _connect(self):
        self.link = await self.device.connect(hci.Address(self.board.id, hci.AddressType.PUBLIC_DEVICE),
                                              own_address_type=hci.OwnAddressType.PUBLIC, timeout=10)
        peer = Peer(self.link)
        await peer.discover_services([SERVICE])
        service = peer.get_services_by_uuid(SERVICE)[0]
        await peer.discover_characteristics([COMMAND, STATUS, KEY], service)
        self.command, self.status, self.key = (service.get_characteristics_by_uuid(u)[0] for u in (COMMAND, STATUS, KEY))

    async def write(self, where, data):
        try:
            await where.write_value(data, with_response=True)
            return 0
        except ProtocolError as error:
            return error.error_code

async def stranger(w):
    from attack import message
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    someone = await Stranger().start(w.radio, board)
    await someone.connect()
    async def nonce(): return struct.unpack('<Q', (await someone.status.read_value())[2:10])[0]
    key = os.urandom(16)
    expect('key without encryption', await someone.write(someone.key, key) in (0x05, 0x0F), True)
    await someone.link.pair()
    expect('key without a window', await someone.write(someone.key, key), 0x83)
    expect('press with an own key', await someone.write(someone.command, message(await nonce(), key=key)), 0x80)
    await board.hold()
    expect('key in the window', await someone.write(someone.key, key), 0)
    expect('press at once without proof', await someone.write(someone.command, message(await nonce(), key=key)) in (0x80, 0x81), True)
    await someone.link.disconnect()
    expect('nothing pressed', await w.pressed(), [0])
    expect('own KVM still works', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1])

async def half_open(w):
    """The board hears the request to connect, and then nothing any more, several times."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    w.radio.ghosts = 2
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    for _ in range(3):
        w.radio.ghosts = 3
        expect('press', await kvm.press(), 'pressed')
        await asyncio.sleep(2.5)
    expect('count', await w.pressed(), [3])
    expect('board is visible', board.controller.le_legacy_advertiser.enabled, True)
    return max(int(m) / 1000 for _, text in kvm.log for m in __import__('re').findall(r'press result=.* ms=(\d+)', text))

async def board_radio_hangs(w):
    """The board's radio chip stops answering. Nobody is there to pull the plug."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    await asyncio.sleep(w.random.uniform(0.5, 9.0))
    seen, start = len(board.log), time.monotonic()
    board.may_restart = 1
    board.controller.crash()
    while not any('ESP-ROM' in text for _, text in board.log[seen:]) and time.monotonic() - start < 80:
        await asyncio.sleep(0.05)
    expect('board restarts itself', any('ESP-ROM' in text for _, text in board.log[seen:]), True)
    back = time.monotonic() - start
    board.controller.deaf = None
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1])
    return back

async def board_radio_silent(w):
    """The board's radio chip says nothing right from the start, once."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    board.deaf, board.may_restart = 'for good', 1
    await w.restart(board)
    board.deaf, start = None, time.monotonic()
    seen = len(board.log)
    while not any('ESP-ROM' in text for _, text in board.log[seen:]) and time.monotonic() - start < 100:
        await asyncio.sleep(0.05)
    expect('board restarts itself', any('ESP-ROM' in text for _, text in board.log[seen:]), True)
    back = time.monotonic() - start
    board.controller.deaf = None
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1])
    return back

async def stranger_occupies(w):
    """Strangers take every connection the board has, and stay."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    for number in range(3):
        await (await Stranger().start(w.radio, board, number)).connect()
    expect('board is full', board.controller.le_legacy_advertiser.enabled, False)
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1])
    return kvm.report('press')['ms'] / 1000

async def stranger_returns(w):
    """Somebody's phone connects again as soon as the board throws it out."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    someone, times = await Stranger().start(w.radio, board), []
    async def cling():
        while True:
            try:
                await someone.connect()
                times.append(time.monotonic())
                while someone.device.connections:
                    await asyncio.sleep(0.05)
            except Exception:
                await asyncio.sleep(0.05)
    w.tasks.append(asyncio.create_task(cling()))
    await asyncio.sleep(3)
    for count in (1, 2, 3):
        expect('press', await kvm.press(), 'pressed')
        expect('count', await w.pressed(), [count])
        await asyncio.sleep(9)
    expect('came back', len(times) >= 2, True)
    return kvm.report('press')['ms'] / 1000

async def kvm_radio_hangs(w):
    """The KVM's radio chip stops answering, once in a search and once in a press.
    ESP-IDF waits 20 s for every answer, so this takes a while; nobody has to help."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    async def hang(after):
        await asyncio.sleep(after)
        kvm.controller.crash('until reset')
    trouble = asyncio.create_task(hang(w.random.uniform(0.8, 1.5)))
    start = time.monotonic()
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    pairing = time.monotonic() - start
    await trouble
    trouble = asyncio.create_task(hang(w.random.uniform(0.05, 0.5)))
    first = await kvm.press()
    await trouble
    count = (await w.pressed())[0]
    honest(first, count)
    expect('next press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [count + 1])
    return f'paired in {pairing:.0f} s, press: {first}'

async def kvm_radio_silent(w):
    """The KVM's radio chip stops answering and stays silent: the KVM says so, and
    the button works again as soon as the chip does, without a restart."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    async def hang(after):
        await asyncio.sleep(after)
        kvm.controller.crash()
    trouble = asyncio.create_task(hang(w.random.uniform(0.8, 3.0)))
    start = time.monotonic()
    expect('search', await kvm.ask('SEARCH'), 'ok')
    view = await kvm.idle(240)
    search = time.monotonic() - start
    expect('search ends', (view['phase'], view['lastSetup']), ('idle', 'no-bluetooth'))
    await trouble
    kvm.controller.deaf = None
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    trouble = asyncio.create_task(hang(w.random.uniform(0.05, 0.6)))
    start = time.monotonic()
    first = await kvm.press(patience=240)
    press = time.monotonic() - start
    await trouble
    kvm.controller.deaf = None
    expect('an answer comes', first in ('pressed', 'not-pressed', 'unclear'), True)
    count = (await w.pressed())[0]
    honest(first, count)
    expect('next press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [count + 1])
    return f'search gives up after {search:.0f} s, press after {press:.0f} s: {first}'

async def lose(w, way, which, job, many=1):
    """In every trial another packet between a program and its radio chip gets lost, `many` in a row. The
    KVM stays honest, and two minutes later at the latest a press works again without anybody's help."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    chip = kvm if which == 'kvm' else board
    board.may_restart = int(chip is board)  # its way out when its radio chip does not tell it something
    if job == 'press':
        expect('pairing', await kvm.pair(board.id, board), 'paired')
    chip.controller.loss = loss = Loss(way, w.number + 1, many)
    start = time.monotonic()
    first = await (kvm.press(patience=240) if job == 'press' else kvm.pair(board.id, board))
    if chip.controller:
        chip.controller.loss = None
    if not loss.names:
        raise NotThere(f'there are only {loss.count}')
    w.note = f'lost: {", ".join(loss.names)}; first: {first}'
    while job != 'press' and first != 'paired' and time.monotonic() - start < 240:
        expect('an answer comes', first in ('not-found', 'not-ready', 'not-reached', 'no-bluetooth', 'hold-button'), True)
        first = await kvm.pair(board.id, board)
    count = (await w.pressed())[0]
    if job == 'press':
        honest(first, count)
    else:
        expect('paired in the end', (first, count), ('paired', 0))
    said, over, tries = None, time.monotonic(), 0
    while said != 'pressed' and time.monotonic() - over < 120:
        tries += 1
        said = await kvm.press(patience=240)
        honest(said, (await w.pressed())[0] - count)
        count = (await w.pressed())[0]
    expect('works again', said, 'pressed')
    return first if tries == 1 else f'{first}, and the next press worked at try {tries}'

async def command_lost(w): return await lose(w, 'to', 'kvm', 'press')
async def event_lost(w): return await lose(w, 'from', 'kvm', 'press')
async def command_lost_pairing(w): return await lose(w, 'to', 'kvm', 'pair')
async def event_lost_pairing(w): return await lose(w, 'from', 'kvm', 'pair')
async def board_command_lost(w): return await lose(w, 'to', 'board', 'press')
async def board_event_lost(w): return await lose(w, 'from', 'board', 'press')
async def board_event_lost_pairing(w): return await lose(w, 'from', 'board', 'pair')
async def many_lost(w):
    """Up to ten in a row, as when the way to the radio chip is full."""
    way, which = ('to', 'from')[w.number % 2], ('kvm', 'board')[w.number // 2 % 2]
    first, many = w.random.randrange(20), w.random.randint(2, 10)
    w.number = first
    return await lose(w, way, which, 'press', many)

async def ends_not_reported(w):
    """The board's radio chip does not say that connections are over. Even numbers: the next ones get new numbers,
    so that after three no place is left and nobody finds the board, until it notices the old ones and starts
    again. Odd: they get the same number, and take the place of the old one."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    board.may_restart = 1
    board.controller.new_handles = w.number % 2 == 0
    board.controller.loss = loss = Loss('from', 1, 3, only='DISCONNECTION_COMPLETE')
    count = 0
    while len(loss.names) < 3:
        expect('press', await kvm.press(), 'pressed')
        count += 1
        await asyncio.sleep(1)
    if board.controller.new_handles:
        expect('board is visible', board.controller.le_legacy_advertiser.enabled, False)
    start, patience = time.monotonic(), 130 if board.controller.new_handles else 10
    while not board.controller.le_legacy_advertiser.enabled and time.monotonic() - start < patience:
        await asyncio.sleep(0.05)
    back = time.monotonic() - start
    expect('board is visible again', board.controller.le_legacy_advertiser.enabled, True)
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [count + 1])
    return back

async def slow_introduction(w):
    """The board's program hears of a connection only after both sides have said which version they
    speak. The KVM's first questions may come earlier, and "refused" would be wrong then."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    board.controller.version_after = w.random.uniform(0.5, 2)
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1])

async def little_memory(w):
    """Video and browsers have used up the KVM's memory: an honest answer, no crash, and
    afterwards everything works again."""
    left, job = (60, 45, 30, 20, 10)[w.number % 5], ('press', 'search')[w.number // 5 % 2]
    w.note = f'{job} with {left} KB'
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    expect('memory', await kvm.ask(f'MEMORY {left}'), 'ok')
    if job == 'press':
        said = await kvm.press(patience=240)
        honest(said, (await w.pressed())[0])
    else:
        said = await kvm.ask('SEARCH')
        if said == 'ok':
            view = await kvm.until(lambda v: v['phase'] == 'idle' or v['found'], 130)
            said = 'found' if view['found'] else view['lastSetup']
        expect('an honest word', said in ('found', 'no-bluetooth'), True)
    count = (await w.pressed())[0]
    expect('memory', await kvm.ask('MEMORY 0'), 'ok')
    if job == 'search':
        expect('pairing', await kvm.pair(board.id, board, search=said != 'found'), 'paired')
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [count + 1])
    return f'{w.note}: {said}'

async def after_wifi_setup(w):
    """The Mini's own Wi-Fi setup used Bluetooth before, and once more in between."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('Wi-Fi setup', await kvm.ask('WIFI'), 'ok')
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    expect('Wi-Fi setup', await kvm.ask('WIFI'), 'ok')
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1])

async def window_end_hangs(w):
    """The board's radio chip stops answering just before the two minutes of an unused window are over."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    await board.hold()
    opened = next(at for at, text in reversed(board.log) if '@WINDOW 1' in text)
    rounds = lambda: [at for at, text in board.log if 'stop advertising' in text]
    while opened + 120 - rounds()[-1] > 4.8 and time.monotonic() < opened + 119.5:
        await asyncio.sleep(0.02)  # right after the last look the board takes at itself before the end
    seen, start = board.starts(), time.monotonic()
    board.may_restart = 1
    board.controller.crash()
    while board.starts() == seen and time.monotonic() - start < 100:
        await asyncio.sleep(0.05)
    expect('board restarts itself', board.starts() > seen, True)
    back = time.monotonic() - start
    board.controller.deaf = None
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1])
    return back

async def radio_off(w):
    """Switching Bluetooth on fails, for example while Wi-Fi setup has it."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    await kvm.ask('RADIO 1')
    expect('search', await kvm.ask('SEARCH'), 'ok')
    expect('says so', (await kvm.idle(20))['lastSetup'], 'no-bluetooth')
    expect('pairing afterwards', await kvm.pair(board.id, board), 'paired')
    await kvm.ask('RADIO 4')
    expect('waits and presses', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1])
    await kvm.ask('RADIO 999')
    expect('gives up', await kvm.press(), 'not-pressed')
    await kvm.ask('RADIO 0')
    expect('afterwards', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [2])


# ---- 10: fingers that are not ready ----------------------------------------
async def finger_states(w):
    await w.fill(1, 0, [dict(switch_mode=True), dict(password=True), dict(battery=9)])
    kvm = w.kvms[0]
    expect('search', await kvm.ask('SEARCH'), 'ok')
    view = await kvm.until(lambda v: len(v['found']) == 3, 30)
    states = {f['id'][-1]: (f['state'], f['battery']) for f in view['found']}
    expect('states', states, {'0': ('switch-mode', 87), '1': ('password', 87), '2': ('ready', 9)})
    expect('with a password', await kvm.pair(w.bots[1].id, search=False), 'password')
    expect('nothing remembered', (await kvm.view())['button'], None)
    expect('wrong mode is changed', await kvm.pair(w.bots[0].id, search=False), 'paired')
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1, 0, 0])
    w.bots[0].switch_mode = True  # somebody changed it in the app later
    expect('changed later', await kvm.press(), 'wrong-mode')
    expect('count', await w.pressed(), [1, 0, 0])
    w.bots[0].switch_mode, w.bots[0].battery = False, 3
    expect('battery empty', await kvm.press(), 'battery-empty')
    expect('count', await w.pressed(), [1, 0, 0])
    expect('battery level', (await kvm.view())['button']['battery'], 3)

# what the finger does differently, what the KVM must say about it, and how long the arm was down each time
SHORT, LONG = PRESS_MS['power-short'], PRESS_MS['power-long']
ODD = {
    'says "not supported" and moves': (dict(says=b'\x05\x48\xc0'), 'unclear', [SHORT]),
    'says "error" and moves': (dict(says=b'\x02'), 'unclear', [SHORT]),
    'gives an empty answer': (dict(says=b''), 'unclear', [SHORT]),
    'gives no answer': (dict(says=None), 'unclear', [SHORT]),
    'takes 2.5 s for every answer': (dict(after=2.5), 'pressed', [SHORT]),
    'takes 4 s for every answer': (dict(after=4), 'not-pressed', []),
    'refuses the hold time': (dict(hold=11, to_hold=b'\x05\xff\x00'), 'finger-refused', []),
    'does not tell its hold time': (dict(hold=11, tells_hold=False), 'not-pressed', []),
    'says yes to the hold time twice, the second time late': (dict(hold=11, echo=1.5), 'pressed', [SHORT]),
    'keeps the old hold time once': (dict(hold=11, keeps_hold=True), 'pressed', [SHORT]),
    'says its state twice': (dict(talks_twice=True), 'pressed', [SHORT]),
    'hangs up once': (dict(hang_ups=1), 'pressed', [SHORT]),
    'always hangs up': (dict(hang_ups=1000), 'not-pressed', []),
    'is just pressed by somebody else': (dict(), 'pressed', [3000, SHORT]),
    'long press': (dict(lets_go=True), 'pressed', [LONG]),
    'long press, link breaks': (dict(), 'unclear', [LONG]),
    'long press, link breaks, arm goes up': (dict(lets_go=True), 'unclear', None),
    'long press, link breaks late, arm goes up': (dict(lets_go=True), 'unclear', None),
}

async def finger_odd(w):
    """Every trial another finger that behaves differently: never a false word, never a second press,
    no long hold time left behind, and the next press works."""
    w.note, (odd, wanted, lengths) = list(ODD.items())[w.number % len(ODD)]
    await w.fill(1, 0, [dict()])
    kvm, bot = w.kvms[0], w.bots[0]
    if 'tell' in w.note:
        bot.tells_hold = False
        expect('pairing without a hold time', await kvm.pair(bot.id), 'finger-refused')
        bot.tells_hold = True
    expect('pairing', await kvm.pair(bot.id), 'paired')
    for name, value in odd.items():
        setattr(bot, name, value)
    if 'somebody' in w.note:
        bot.press(3)
    pressing = asyncio.create_task(kvm.press('power-long' if 'long press' in w.note else 'power-short'))
    if 'link breaks' in w.note:
        while not bot.presses and not pressing.done():
            await asyncio.sleep(0.05)
        await asyncio.sleep(w.random.uniform(*((8.5, 10) if 'late' in w.note else (0.5, 5))))
        w.radio.silence(6)
        if 'late' in w.note:
            w.radio.lose_links(bot.controller)  # or the arm would be down for the whole time before the finger knows
    expect('press', await pressing, wanted)
    done = [3000 if abs(ms - 3000) < SLACK_MS else ms for ms in (await w.lengths())[0]]
    if lengths is None:  # the arm went up with the link
        expect('one press that was too short', len(done) == 1 and done[0] < LONG, True)
    else:
        expect('presses', done, lengths)
    if wanted == 'pressed':
        expect('hold time left behind', bot.hold, 0)
    bot.lets_go, bot.hang_ups, bot.to_hold, bot.after, bot.tells_hold = False, 0, bot.OK, 0.1, True
    expect('next press', await kvm.press(), 'pressed')
    expect('its length', (await w.lengths())[0][len(done):], [SHORT])
    return w.note

async def finger_taken(w):
    """The SwitchBot app holds the finger: it still shows up but takes no second connection."""
    await w.fill(1, 0, [dict()])
    kvm, bot = w.kvms[0], w.bots[0]
    w.radio.taken.add(bot.controller)
    expect('taken', await kvm.pair(bot.id), 'not-reached')
    w.radio.taken.clear()
    expect('afterwards', await kvm.pair(bot.id, search=False), 'paired')
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [1])


async def nothing_there(w):
    """The app holds the finger, which then stays silent, and the board has no power."""
    await w.fill(1, 0, [dict()])
    kvm, bot = w.kvms[0], w.bots[0]
    await bot.device.stop_advertising()
    expect('search', await kvm.ask('SEARCH'), 'ok')
    expect('says so', (await kvm.idle(130))['lastSetup'], 'nothing-found')
    await bot.advertise()
    expect('afterwards', await kvm.pair(bot.id), 'paired')


# ---- the button and the light on the board ----------------------------------
async def hold_button(w):
    await w.fill(0, 1)
    board = w.boards[0]
    def seen(word): return sum(word in text for _, text in board.log)
    await board.hold(2.5)
    await asyncio.sleep(1)
    expect('held briefly', (seen('@WINDOW 1'), seen('@LIGHT 1')), (0, 0))
    await board.hold(3.3)
    await asyncio.sleep(2)
    expect('held for 3 s', seen('@WINDOW 1'), 1)
    expect('blinks', 3 <= seen('@LIGHT 1') <= 6, True)
    await board.hold(8)
    expect('a long hold counts once', seen('@WINDOW 1'), 2)


# ---- the clocks ------------------------------------------------------------
async def time_limits(w):
    """The search ends by itself, and so does the board's window."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    await board.hold()
    start = time.monotonic()
    await asyncio.sleep(15)
    expect('search', await kvm.ask('SEARCH'), 'ok')
    searching = time.monotonic()
    state = lambda v: (kvm.listed(v, board.id) or {}).get('state')
    expect('ready', state(await kvm.until(lambda v: state(v) == 'ready', 20)), 'ready')
    expect('nothing paired yet', await kvm.press(), 'No power button is set up')
    expect('window closes', state(await kvm.until(lambda v: state(v) == 'hold-button', 125)), 'hold-button')
    window = time.monotonic() - start
    expect('light off', [text for _, text in board.log if '@LIGHT' in text][-1], '@LIGHT 0')
    expect('search ends', (await kvm.idle(60))['phase'], 'idle')
    search = time.monotonic() - searching
    expect('too late', await kvm.pair(board.id, search=False), 'hold-button')
    expect('with the button', await kvm.pair(board.id, board), 'paired')
    expect('times', (118 <= window <= 126, 118 <= search <= 126), (True, True))
    return f'search {search:.0f} s, window {window:.0f} s'


async def many_times(w):
    """The same KVM searches, pairs and presses again and again without a restart.
    Every round switches Bluetooth on and off three times or more, and must give all memory back."""
    await w.fill(1, 0, [dict()])
    kvm, bot, free = w.kvms[0], w.bots[0], []
    for number in range(1, ROUNDS + 1):
        expect(f'pairing {number}', await kvm.pair(bot.id), 'paired')
        expect(f'press {number}', await kvm.press(), 'pressed')
        expect(f'count {number}', await w.pressed(), [number])
        free += [int(text.split()[1]) for _, text in kvm.log if '@HEAP' in text][-1:]
    if free:  # only the simulated KVM says how much it has
        expect(f'memory is given back: {free}', free[1] - free[-1] < 500, True)
    return f'{ROUNDS} rounds'


# ---- only with the changed programs of mistakes.py ---------------------------
async def guard_timer(w):
    """The board's press task hangs in every short press: the guard timer opens the relay 0.3 s later."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    board.may_restart, board.may_say = 1, ('the guard timer opened the relay',)
    said = await kvm.press()
    (held,), = await w.lengths()
    expect(f'opened after {held} ms', abs(held - 800) <= SLACK_MS, True)
    expect('press', said, 'unclear')
    expect('starts of the board', board.starts(), 2)
    expect('next press', await kvm.press('power-long'), 'pressed')
    expect('presses', await w.lengths(), [[held, PRESS_MS['power-long']]])
    return held

async def fresh_start(w):
    """The board starts afresh after a minute instead of a day, but not while its button waits for a KVM."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    board.may_restart = 1
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    await board.hold()
    await asyncio.sleep(75)
    expect('starts while the window is open', board.starts(), 1)
    expect('press', await kvm.press(), 'pressed')
    start = time.monotonic()
    while board.starts() == 1 and time.monotonic() - start < 90:
        await asyncio.sleep(0.05)
    expect('starts', board.starts(), 2)
    board.may_restart = 9  # every minute from now on
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [2])

async def kvm_clocks(w):
    """A result is forgotten after 15 s instead of ten minutes, and a job is stuck after 25 s instead of
    five minutes: then the KVM restarts, says "unclear", and works again."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    expect('press', await kvm.press(), 'pressed')
    await asyncio.sleep(10)
    expect('result after 10 s', (await kvm.view())['lastPress'], 'pressed')
    await asyncio.sleep(8)
    view = await kvm.view()
    expect('result after 18 s', (view['presses'], view['lastPress']), (1, ''))
    kvm.may_restart = 1
    kvm.controller.crash()
    expect('press', await kvm.ask('PRESS power-short'), 'ok')
    start = time.monotonic()
    while kvm.starts() == 1 and time.monotonic() - start < 40:
        await asyncio.sleep(0.05)
    expect('starts', kvm.starts(), 2)
    kvm.controller.deaf = None
    await kvm.expect('READY', 20)
    view = await kvm.view()
    expect('after the restart', (view['phase'], view['presses'], view['lastPress']), ('idle', 2, 'unclear'))
    expect('press', await kvm.press(), 'pressed')
    expect('count', await w.pressed(), [2])


SWEEPS = {'command_lost', 'event_lost', 'command_lost_pairing', 'event_lost_pairing', 'board_event_lost_pairing',
          'board_command_lost', 'board_event_lost'}  # try the 1st, 2nd, 3rd ... of something, up to the last one
BAD_RADIO = {'relay_busy', 'relay_poor', 'finger_random', 'finger_public'}  # a second try is allowed, but not for most of them


async def trial(name, number):
    world = World(name, number)
    world.weather()
    try:
        value = await asyncio.wait_for(globals()[name](world), SECONDS.get(name, 480))
        expect('trouble', world.trouble(), '')
        return None, value
    except NotThere as error:
        return error, None
    except Exception as error:
        return await explain(world, error, f'{RUN}/{PREFIX}fail_{name}_{number}.log'), None
    finally:
        await world.close()


async def explain(world, error, file):
    """One line about a failed trial, and its logs in a file. It is excused only when an emulated chip stands
    still, nothing else is wrong and nobody saw a false result."""
    stopped, hung = await emulator_stopped((*world.kvms, *world.boards))
    trouble = world.trouble()
    presses = sum('@RELAY 1' in text for board in world.boards for _, text in board.log) + sum(len(b.presses) for b in world.bots)
    taps = sum(kvm.taps for kvm in world.kvms)
    if presses > taps:
        trouble = f'{presses} presses for {taps} taps {trouble}'
    text = ' '.join(str(part) for part in (f'{type(error).__name__}: {error}', world.note, trouble, hung) if part)
    with open(file, 'w') as log:
        log.write(text + '\n' + ''.join(traceback.format_exception(error)))
        for chip in (*world.kvms, *world.boards):
            log.writelines(f'{chip.name} {at:.2f} {line}\n' for at, line in chip.log)
    return ('EMULATOR ' if stopped and excusable(error) and not trouble else 'FAILED ') + text


async def run_cases(planned, trial, at_once):
    """Runs trial(number) for every planned number until each has a result that counts.

    A trial in which the emulator stood still says nothing: it is repeated under the same number, or its
    case would never be tried. Returns ({number: (error, value)}, what was excused, numbers that do not exist)."""
    gate = asyncio.Semaphore(at_once)
    async def one(number):
        async with gate:
            return number, *await trial(number)
    counted, excused, absent = {}, [], set()
    for _ in range(4):
        left = [n for n in planned if n not in counted and not (n in absent and n > max(counted, default=0))]
        if not left or len(excused) > allowance(planned):
            break
        for number, error, value in await asyncio.gather(*map(one, left)):
            if isinstance(error, NotThere):
                absent.add(number)
            elif error and error.startswith('EMULATOR'):
                excused.append(f'{number}: {error}')
            else:
                counted[number] = error, value
                absent.discard(number)
    return counted, excused, absent


def allowance(planned):
    """So many trials of one scenario may be excused; all_groups.sh allows a tenth over all of them."""
    return max(1, len(planned) // 3)


async def main():
    name, trials = sys.argv[1], int(sys.argv[2])
    first = int(sys.argv[4]) if len(sys.argv) > 4 else 0
    planned = range(first, first + trials)
    counted, excused, absent = await run_cases(planned, lambda n: trial(name, n), int(sys.argv[3]) if len(sys.argv) > 3 else 6)
    good = [value for error, value in counted.values() if error is None]
    numbers = [v for v in good if isinstance(v, (int, float))]
    texts = collections.Counter(v for v in good if isinstance(v, str))
    exist = [n for n in planned if n not in absent]
    missing = [n for n in exist if n not in counted]
    print(f'{name}: {len(good)} of {len(exist)}, {len(excused)} excused' +
          (f', mean {sum(numbers) / len(numbers):.1f}, longest {max(numbers):.1f}' if numbers else ''), dict(sorted(texts.items())) or '')
    for text in excused:
        print(f'   {text}')
    for number, (error, _) in sorted(counted.items()):
        if error:
            print(f'   {number}: {error}')
    again = sum(isinstance(v, str) and v.startswith('first ') for v in good)
    wrong = {'planned cases without a result: ' + ', '.join(map(str, missing)): missing,
             'more excused than allowed': len(excused) > allowance(planned),
             'the last packet was not reached, plan more trials': name in SWEEPS and not absent,
             f'{again} needed a second try': name in BAD_RADIO and again > 0.7 * len(good)}
    for text in (text for text, is_wrong in wrong.items() if is_wrong):
        print(f'   FAILED {text}')
    sys.exit(0 if len(good) == len(exist) > 0 and not any(wrong.values()) else 1)

if __name__ == '__main__':
    asyncio.run(main())
