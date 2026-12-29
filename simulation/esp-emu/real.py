"""The real firmware images in Espressif's own emulator, inside the same tests as pairing.py.

usage: real.py <scenario> <trials> [trials at the same time] [kvm: real|sim] [board: real|sim]
The relay board runs on an emulated ESP32-C6. The Mini runs on an ESP32-P4 with
its radio chip, an ESP32-C5, on the emulated SDIO bus; it is asked over Wi-Fi,
through its own network interface. Only the innermost Bluetooth part of the two
radio chips is a stand-in: ours, with the lossy radio from radio.py.
"""
import argparse
import asyncio
import contextlib
import http.client
import json
import os
import re
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]
from paths import RUN, WORK  # noqa: E402

sys.path.insert(0, f'{WORK}/esp-emu/tools')

from bumble.transport.common import StreamPacketSink  # noqa: E402
from cosim_tcp import wire  # noqa: E402
from cosim_tcp.device import Device, Session  # noqa: E402
from cosim_tcp.devices.clock import Clock  # noqa: E402

import endure  # noqa: E402
import network  # noqa: E402
import pairing  # noqa: E402
import rescue  # noqa: E402
from chips import GDB, Chip, HciPort, Kvm, VirtualChip, _running, expect  # noqa: E402
from seed import TOKENS  # noqa: E402

EMULATOR = f'{WORK}/esp-emu/esp-emu'
RELAY, LED, BUTTON = 2, 7, 9


def free_port():
    with socket.create_server(('127.0.0.1', 0)) as server:
        return server.getsockname()[1]


class Pins(Device):
    """Presses the button and watches relay and light, with the chip's own time."""
    def __init__(self, board):
        super().__init__(None)
        self.board = board

    def claims(self):
        return [wire.gpio_claim(1 << BUTTON, 1 << RELAY | 1 << LED)]

    def gpio(self, pin, level):
        word = {RELAY: '@RELAY', LED: '@LIGHT'}.get(pin)
        # Without power the emulator calls every pin high, because nobody drives it. A real relay is open then.
        if word and self.board.on:
            self.board.log.append((time.monotonic(), f'{word} {int(bool(level))} {self.bus.now // 1_000_000}'))


class UsbCable(Device):
    """The computer's end of the USB cable. It sets the Mini up as a USB device when the computer switches on, and takes
    that back when it switches off, because the emulator cannot take the 5 V away. It keeps the port all the time: the
    emulator's own computer would take it at once, without the pauses of a real one, and after one of about 40 times
    the Mini's port does not answer any more."""
    ADDRESS, CONFIGURATION = 5, 9  # the numbers of these requests

    def __init__(self, on):
        super().__init__(None)
        self.on, self.there, self.addressed = on, False, False

    def claims(self):
        return [wire.usb_host_claim(0)]

    def usb_link(self, attached, speed):
        self.there, self.addressed = attached, False
        if self.on:
            self.set_up()

    def set_up(self):
        if self.there:
            self.request(self.CONFIGURATION if self.addressed else self.ADDRESS)

    def request(self, number):
        value = 1 if number == self.ADDRESS else int(self.on)
        self.bus.usb_transfer(number, 0, setup=struct.pack('<BBHHH', 0, number, value, 0, 0), timeout_us=1_000_000)

    def usb_result(self, number, status, data, sent):
        if status == 'ok' and number == self.ADDRESS:
            self.addressed = True
            self.request(self.CONFIGURATION)


def leave(session):
    """Takes the devices of a session off their chip."""
    with contextlib.suppress(OSError):  # the emulator may be gone already
        session.sock.shutdown(socket.SHUT_RDWR)


# The emulator's gateway answers pings only when it lets everything out too. This keeps the whole emulator on this computer.
CLOSED = ('sandbox-exec', '-p', '(version 1)(allow default)(deny network-outbound (remote ip "*:*"))'
                                '(allow network-outbound (remote ip "localhost:*"))(allow network-outbound (remote unix))')


class Real:
    """One esp-emu process: console, Bluetooth line, switch for the power."""
    def __init__(self, device, chip, image, elf, *options):
        self.name, self.chip, self.elf, self.options = device.name, chip, elf, options
        self.debugged, self.first_tick, self.gdb_free = chip in device.debugged, device.first_tick.get(chip), asyncio.Lock()
        self.wrapper = CLOSED if device.pings else ()
        self.folder = tempfile.mkdtemp(prefix='pb')
        self.image = f'{self.folder}/flash.bin'
        shutil.copyfile(image, self.image)
        self.process, self.on_line, self.log = None, None, []

    async def launch(self, hci=False, halted=True):
        self.control = free_port()
        command = [*self.wrapper, EMULATOR, '--config', f'{HERE}/settings.json', '--chip', self.chip, '--firmware', self.image,
                   '--elf', self.elf, '--control-tcp', f'127.0.0.1:{self.control}', '--no-panic-intercept', *self.options]
        if self.debugged or self.first_tick:
            self.gdb = free_port()
            command += ['--gdb', str(self.gdb), *(['--gdb-halt'] if self.first_tick and halted else [])]
        if hci:
            ready = asyncio.Event()
            self.port = HciPort(ready)
            self.server = await asyncio.get_running_loop().create_server(lambda: self.port, '127.0.0.1', 0)
            number = self.server.sockets[0].getsockname()[1]
            command += ['--ble-hci', f'tcp:127.0.0.1:{number}']
        self.process = await asyncio.create_subprocess_exec(
            *command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        _running.add(self.process)
        self.reader = asyncio.create_task(self.read())
        if self.first_tick and halted:
            await self.set_clock()
        if hci:
            await asyncio.wait_for(ready.wait(), 20)

    async def set_clock(self):
        """At the next start, as FreeRTOS does it for its own tests of the overflow with configINITIAL_TICK_COUNT."""
        said = await self.inside('break xPortStartScheduler', 'continue', f'set var xTickCount = {self.first_tick}u',
                                 'printf "IS %u\\n", xTickCount', 'delete')
        expect(f'first tick: {said[-400:]}', f'IS {self.first_tick}' in said, True)

    async def read(self):
        """Never stops before the emulator does: with nobody reading, the emulator would wait for ever."""
        rest = b''
        while data := await self.process.stdout.read(65536):
            *lines, rest = (rest + data).split(b'\n')
            for line in lines:
                text = re.sub(r'\x1b\[[0-9;]*m', '', line.decode(errors='replace')).strip()
                self.log.append((time.monotonic(), text))
                if self.on_line:
                    self.on_line(text)

    async def inside(self, *commands):
        """Lets gdb do this in the running chip, and returns what it says."""
        async with self.gdb_free:
            while not any('GDB stub listening' in text for _, text in self.log):  # a try would let a halted chip go
                await asyncio.sleep(0.05)
            gdb = await asyncio.create_subprocess_exec(
                GDB, '-batch', '-nx', self.elf, *(part for command in (f'target remote 127.0.0.1:{self.gdb}', *commands, 'detach')
                                                  for part in ('-ex', command)),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            return (await asyncio.wait_for(gdb.communicate(), 60))[0].decode(errors='replace')

    async def join(self, port, *devices):
        """Connects devices of ours to the chip, until leave()."""
        for _ in range(50):
            try:
                session = await asyncio.to_thread(Session, port, devices)
                break
            except OSError:
                await asyncio.sleep(0.1)
        threading.Thread(target=session.run, daemon=True).start()
        return session

    async def tell(self, text):
        reader, writer = await asyncio.open_connection('127.0.0.1', self.control)
        writer.write(text.encode() + b'\n')
        answer = (await asyncio.wait_for(reader.readline(), 10)).decode().strip()
        writer.close()
        return answer

    async def stop(self):
        if self.process and self.process.returncode is None:
            self.process.kill()
            await self.process.wait()
        _running.discard(self.process)
        shutil.rmtree(self.folder, ignore_errors=True)


class RadioChip:
    """What both devices share: the stand-in for the radio, power off and on."""
    debugged = ()  # the chips, like 'esp32p4', that inside() must reach: gdb's port is open to the whole network then
    first_tick = {}  # where the counter of FreeRTOS's clock starts on a chip, instead of 0
    pings = False  # whether the gateway answers them; needs macOS

    async def frozen(self):
        return None

    def plug_in(self, port):
        self.controller = VirtualChip(self.name, host_source=port, host_sink=StreamPacketSink(port.transport),
                                      link=self.radio, public_address=self.address)
        self.controller.deaf, self.controller.stubborn = self.deaf, self.stubborn
        if port.early is not None:
            port.plugged_in()

    def fill_in(self, name, radio, address):
        self.name, self.radio, self.address, self.id = name, radio, address, address
        self.log, self.lines, self.holding, self.controller, self.on = [], asyncio.Queue(), None, None, False
        self.processes, self.deaf, self.stubborn = [], None, False

    def starts(self):
        return sum('ESP-ROM' in text for _, text in self.log)

    async def power_off(self):
        if self.on:
            await asyncio.sleep(0.3)  # what the pins did until now is still on its way here
            self.radio.power_off(self.controller)
            self.on = False
            # the Mini before its radio chip: it would wait in the middle of a question to a chip that is off
            for one in reversed(self.processes):
                await one.tell('en low')

    async def power_on(self, port):
        self.plug_in(port)
        self.on = True
        for one in self.processes:
            await one.tell('en high')

    async def close(self):
        for one in self.processes:
            await one.stop()


class RealBoard(RadioChip, Chip):
    def __init__(self, name, radio, address):
        self.fill_in(name, radio, address)

    async def start(self):
        if self.processes:
            await self.power_on(self.processes[0].port)
        else:
            pins = free_port()
            chip = Real(self, 'esp32c6', f'{RUN}/real_board.bin', f'{WORK}/build/board-real/pb_board.elf',
                        '--net', 'user,net=10.0.2.0/24,restrict=yes', '--cosim-tcp', f'127.0.0.1:{pins}')
            chip.log = self.log
            chip.on_line = self.heard
            self.processes = [chip]
            await chip.launch(hci=True)
            self.plug_in(chip.port)
            self.on = True
            self.pins = await chip.join(pins, Pins(self))
        await self.expect('READY', 60)

    def heard(self, text):
        if match := re.search(r'@(\w+)(.*)', text):
            self.lines.put_nowait((match[1], match[2].split(), time.monotonic()))

    def hold(self, seconds=3.3):
        """By the chip's own clock, which falls behind when this computer is busy."""
        start = self.pins.now
        end = start + int(seconds * 1e9)
        self.pins.drive(BUTTON, False, start)
        self.pins.drive(BUTTON, True, end)
        async def finger():
            while self.pins.now < end:
                await asyncio.sleep(0.05)
        self.holding = asyncio.create_task(finger())
        return self.holding


# What the router can do to the Mini. The emulator has no switch for its Wi-Fi, so gdb changes one instruction or two in
# the memory of the running radio chip, and puts them back afterwards: where, what is there, what comes there.
# It can only do that to functions that lie in the chip's memory, not in its flash.
ROUTER = {
    # every packet from the air counts as damaged (li a0, 1; ret). No beacons, as when the router is off.
    'away': ('&ppRxProtoProc', 0x1101415c, 0x80824505),
    # what comes after the join is thrown away (li a0, 1; ret), so also the messages about the key
    'refuses': ('&sta_rx_eapol', 0x1101425c, 0x80824505),
    # the same without the messages about the key (li a0, 1 for addi a0, a0, 1): joined, and no answer about an address
    'gives no address': ('&sta_rx_eapol + 170', 0x40f20505, 0x40f24505),
}


class RealMini(RadioChip, Kvm):
    fault = patched = ''  # what the router does, a word from ROUTER, and what the radio chip's program does now
    opens = ()  # more of its ports that this computer must reach, like 'tcp:443'; opened[...] is where
    door = None  # the port for MCP, when something stands between the agent and the Mini

    def __init__(self, name, radio, address):
        self.fill_in(name, radio, address)
        self.router_free, self.clocks, self.usb = asyncio.Lock(), [], None

    async def start(self):
        seen = len(self.log)
        if self.processes:
            await self.power_on(self.processes[0].port)
        else:
            self.web, *self.cosim = (free_port() for _ in range(3))
            self.opened = {'tcp:80': self.web, **{port: free_port() for port in self.opens}}
            folder = tempfile.mkdtemp(prefix='pb', dir='/tmp')  # the path of a socket must be short
            socket = f'{folder}/s'
            c5 = Real(self, 'esp32c5', f'{RUN}/real_c5.bin', f'{WORK}/c5/src/slave/build/network_adapter.elf',
                      '--hosted', f'bridge:slave:{socket}', '--cosim-tcp', f'127.0.0.1:{self.cosim[0]}',
                      '--net', 'user,net=10.0.2.0/24' + ',restrict=yes' * (not self.pings) + ''.join(
                          f',hostfwd={port.replace(":", f":127.0.0.1:{here}-:")}' for port, here in self.opened.items()))
            p4 = Real(self, 'esp32p4', os.environ.get('PB_REAL_MINI', f'{RUN}/real_mini.bin'), f'{WORK}/mini/build-wifi/jetkvm-mini.elf',
                      '--psram-size', '32M', '--hosted', f'bridge:host:{socket}', '--hosted-reset-gpio', '9',
                      '--cosim-tcp', f'127.0.0.1:{self.cosim[1]}')
            self.c5, self.p4, self.socket_folder = c5, p4, folder
            p4.log = self.log
            c5.on_line = self.radio_chip_says
            self.processes = [c5, p4]
            await c5.launch(hci=True, halted=False)
            self.plug_in(c5.port)
            for _ in range(100):
                if os.path.exists(socket):
                    break
                await asyncio.sleep(0.05)
            # The Mini starts its radio chip once more, and only that start counts.
            clock = asyncio.create_task(c5.set_clock()) if c5.first_tick else None
            await p4.launch()
            if clock:
                await clock
            self.on = True
        await self.online(seen, 300)

    def radio_chip_says(self, text):
        self.log.append((time.monotonic(), 'C5: ' + text.replace('ESP-ROM', 'ROM')))
        if 'Emulator restarted' in text and self.controller:  # by itself, after a crash: a real one forgets its search too
            self.controller.go_quiet()
        if 'Returned from app_main' in text:  # it has started again, with its program as it was
            self.patched = ''
            if self.fault:
                self.applying = asyncio.create_task(self.router(self.fault))

    async def router(self, fault=''):
        """From now on the router is 'away', 'refuses' or 'gives no address'; without a word it is as it should be."""
        self.fault = fault
        async with self.router_free:
            commands, wanted = [], []
            for name, old, new in ((self.patched, 2, 1), (self.fault, 1, 2)) if self.patched != self.fault else ():
                if name:
                    place = '{int}((char *)' + ROUTER[name][0] + ')'
                    commands += [f'printf "IS %08x\\n", {place}', f'set {place} = {ROUTER[name][new]}', f'printf "IS %08x\\n", {place}']
                    wanted += [ROUTER[name][old], ROUTER[name][new]]
            if wanted:
                said = await self.c5.inside(*commands)
                if [int(value, 16) for value in re.findall(r'IS (\w+)', said)] != wanted:
                    raise RuntimeError(f'gdb could not change the radio chip: {said[-400:]}')
            self.patched = self.fault
            self.log.append((time.monotonic(), f'@ROUTER {self.fault or "is back"}'))

    async def hurry(self, rate=None):
        """Both chips' clocks run so many times as fast as real ones, or as always. The room does not hurry with them:
        only for waiting, not while Bluetooth is connected."""
        for session in self.clocks:
            leave(session)
        self.clocks = [await chip.join(port, Clock(argparse.Namespace(quantum_ms=40, rate=rate, for_ms=0)))
                       for chip, port in zip((self.c5, self.p4), self.cosim)] if rate else []

    async def plug(self, on):
        """The computer at the USB cable switches on or off."""
        if self.usb:
            cable = self.usb.devices[0]
            cable.on = on
            cable.set_up()
        else:
            self.usb = await self.p4.join(self.cosim[1], UsbCable(on))

    async def online(self, seen, seconds):
        # Without an address in time, the Mini starts its own Wi-Fi setup over Bluetooth and tries again later.
        # Nobody asks before it has one: the emulator's network keeps such a question and may lose the address over it.
        await self.says('Wi-Fi link:', seen, seconds)
        await self.view()
        able = (await asyncio.to_thread(self.call, 'getDeviceCapabilities'))['result']
        expect('the panel is in the menu', {'extensions', 'power_button'} <= set(able), True)

    async def says(self, word, seen, seconds):
        end = time.monotonic() + seconds
        while not any(word in text for _, text in self.log[seen:]):
            if time.monotonic() > end:
                raise TimeoutError(f'the Mini never says "{word}"')
            await asyncio.sleep(0.1)

    async def radio_chip_off(self, seconds):
        """The radio chip alone loses its power."""
        self.radio.power_off(self.controller)
        await self.c5.tell('en low')
        await asyncio.sleep(seconds)
        self.plug_in(self.c5.port)
        await self.c5.tell('en high')

    def call(self, method, role='admin', **params):
        return self.post(self.web, '/api/rpc', method, role, params)

    def mcp(self, method, role='control', **params):
        return self.post(self.door or self.web, '/api/mcp', method, role, params)

    async def tool(self, name, role='control', **arguments):
        """What an agent does: (whether it worked, the text of the answer). An answer that gets lost is a ConnectionError."""
        answer = await asyncio.to_thread(self.mcp, 'tools/call', role, name=name, arguments=arguments)
        if 'error' in answer:
            return False, answer['error']['message']
        result = answer['result']
        return not result.get('isError'), '\n'.join(part['text'] for part in result['content'] if part['type'] == 'text')

    def post(self, port, path, method, role, params):
        body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}).encode()
        request = urllib.request.Request(f'http://127.0.0.1:{port}{path}', body, {
            'Authorization': f'Bearer {TOKENS[role]}', 'Host': '10.0.2.2'})
        start = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=60 if 'mcp' in path else 30) as answer:  # power_status waits up to 30 s
                return json.load(answer)
        except urllib.error.HTTPError as error:
            return json.load(error)
        finally:
            if time.monotonic() - start > 2:
                self.log.append((time.monotonic(), f'@SLOW {params.get("name", method)} {time.monotonic() - start:.1f} s'))

    async def ask(self, text, presses=None):
        """PRESS goes with the number that the Mini gives now, or with an older one."""
        word, _, value = text.partition(' ')
        if word == 'PRESS' and presses is None:
            presses = (await self.view()).get('presses', 0)  # JetKVM's own program has none, and ignores it
        name, params = {'SEARCH': ('searchPowerButton', {}), 'PAIR': ('pairPowerButton', {'id': value}),
                        'PRESS': ('setATXPowerAction', {'action': value, 'presses': presses})}[word]
        self.taps += word == 'PRESS'
        answer = await asyncio.to_thread(self.call, name, **params)
        self.taps -= word == 'PRESS' and 'error' in answer
        return 'ok' if 'error' not in answer else str(answer['error'].get('data') or answer['error']['message'])

    async def view(self, seconds=120):
        """Asks again when the Mini is away, like the panel."""
        end = time.monotonic() + seconds
        while True:
            try:
                answer = await asyncio.to_thread(self.call, 'getPowerButton')
                if 'result' in answer:
                    return answer['result']
            except (OSError, http.client.HTTPException) as error:
                answer = error
            if time.monotonic() > end:
                raise TimeoutError(f'the Mini does not answer over the network: {answer}')
            await asyncio.sleep(0.5)

    async def frozen(self):
        """The link between the two emulated chips can lose its place when the radio chip stops in the middle of a message.
        The Mini then stands still for ten seconds each time it reads from that chip, and its clock runs at about a tenth
        of the usual speed. With a program that loops by itself, it was still two fifths. Only since the last start: that sets
        the clock back."""
        start = max((number for number, (_, text) in enumerate(self.log) if 'ESP-ROM' in text), default=0)
        clock = [(at, int(match[1]) / 1000) for at, text in self.log[start:] if (match := re.match(r'[IWE] \((\d+)\)', text))]
        before = [one for one in clock if one[0] <= clock[-1][0] - 60]
        if not before:
            return None
        real, own = (last - first for last, first in zip(clock[-1], before[-1]))
        if not 0 <= own < real / 6:
            return None
        watchdog = 'Task watchdog got triggered'
        if (sum(watchdog in text for _, text in self.log) ==
                sum('CPU 0: sdio_read' in text for _, text in self.log[start:])):  # only ever the task that waits there
            self.may_say = (*self.may_say, watchdog)
        return 'stopped', [self.LINK]

    async def close(self):
        self.fault = ''
        for session in (*self.clocks, *filter(None, [self.usb])):
            leave(session)
        await super().close()
        shutil.rmtree(self.socket_folder, ignore_errors=True)


class RealWorld(pairing.World):
    real_kvm = real_board = True
    debugged, first_tick, opens, pings = (), {}, (), False  # see there

    async def fill(self, kvms=1, boards=0, bots=()):
        await super().fill(0, 0, bots)
        self.kvms = [(RealMini if self.real_kvm else lambda *a: Kvm(a[0], pairing.KVM_IMAGE, *a[1:]))(
            f'kvm{n}', self.radio, f'D0:00:00:00:00:1{n}') for n in range(kvms)]
        self.boards = [(RealBoard if self.real_board else lambda *a: Chip(a[0], pairing.BOARD_IMAGE, *a[1:]))(
            f'board{n}', self.radio, f'D0:00:00:00:00:2{n}') for n in range(boards)]
        for board in self.boards:
            board.id = board.address
        for device in (*self.kvms, *self.boards):
            device.debugged, device.first_tick, device.opens, device.pings = self.debugged, self.first_tick, self.opens, self.pings
        await asyncio.gather(*(item.start() for item in (*self.kvms, *self.boards)))
        return self

    async def close(self):
        await super().close()
        with open(f'{RUN}/real_notes.txt', 'a') as file:
            for kvm in self.kvms if self.real_kvm else ():
                setups = sum('BLE Wi-Fi provisioning started' in text for _, text in kvm.log)
                slow = [text for _, text in kvm.log if '@SLOW' in text]
                file.write(f'{self.name} {kvm.name}: Wi-Fi setups over Bluetooth before: {setups}, slow answers: {slow}\n')


# ---- What only the complete firmware can show ----------------------------
async def wifi_lost(w):
    """The Mini leaves its Wi-Fi and searches for it again in the middle of a press."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    def times(word): return [at for at, text in kvm.log if word in text]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    during = 0
    for number, band in enumerate(('2.4ghz', 'auto', '2.4ghz', 'auto'), 1):
        # JetKVM's firmware leaves the Wi-Fi 3 s after this question, so the press starts before that
        expect('new band', 'error' in await asyncio.to_thread(kvm.call, 'setWifiBand', band=band), False)
        await asyncio.sleep(w.random.uniform(0.5, 2.5))
        start = time.monotonic()
        expect('answer', await kvm.ask('PRESS power-short'), 'ok')
        expect(f'press {number}', (await kvm.idle(200))['lastPress'], 'pressed')
        expect('count', await w.pressed(), [number])
        # the next tap needs the network again
        end = time.monotonic() + 120
        while len(times('Wi-Fi link:')) <= number:
            expect(f'back on the Wi-Fi after press {number}', time.monotonic() < end, True)
            await asyncio.sleep(0.5)
        during += any(start < at < times('press result=')[-1] for at in times('wifi station stopped'))
        await asyncio.sleep(1)
    expect('gone during at least one press', during > 0, True)
    return f'4 times back on the Wi-Fi, {during} times gone during the press'


async def unplug(kvm):
    await kvm.power_off()
    kvm.log.append((time.monotonic(), '@OFF'))
    await asyncio.sleep(1)


async def radio_chip_dies(w):
    """The Mini's radio chip alone is off for two seconds: while nothing happens, in a search, in a long press, before
    the Mini has its first address."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    kvm.may_restart = 1  # the driver of the radio chip knows no other way
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    doing = ('nothing', 'SEARCH', 'PRESS power-long', 'start')[w.number % 4]
    if doing == 'start':
        await unplug(kvm)
    starts, seen = kvm.starts(), len(kvm.log)
    if doing == 'start':
        starting = asyncio.create_task(kvm.start())
        await kvm.says('C5 Wi-Fi ready', seen, 60)
    elif doing != 'nothing':
        expect('answer', await kvm.ask(doing), 'ok')
    await asyncio.sleep(w.random.uniform(0, 8))
    await kvm.radio_chip_off(2)
    during = [text for _, text in kvm.log[seen:]]
    if doing == 'start':
        expect('no address yet', any('Wi-Fi link:' in text for text in during), False)
        await starting
    elif 'PRESS' in doing:
        expect('still in the press', any('press result=' in text for text in during), False)
    await asyncio.sleep(5)
    view = await kvm.idle(240)
    before = (await w.lengths())[0]
    if 'PRESS' in doing:
        expect('no other press', before in ([], [11000]), True)
        pairing.honest(view['lastPress'], len(before))
    expect('press afterwards', await kvm.press(), 'pressed')
    expect('presses', (await w.lengths())[0], before + [500])
    return f'{doing}: {kvm.starts() - starts} starts, pressed {before}, said {view["lastPress"]!r}'


async def radio_chip_late(w):
    """The radio chip does not start together with the Mini, only later. The Mini must find it without any help."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    kvm.may_restart = 1
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    await unplug(kvm)
    # without its first program (at 0x2000) the chip has power and does nothing
    program = f'{kvm.c5.folder}/program'
    expect('read', (await kvm.c5.tell(f'read-region 0x2000 0x1000 {program}'))[:2], 'ok')
    expect('erase', (await kvm.c5.tell('erase-region 0x2000 0x1000'))[:2], 'ok')
    seen = len(kvm.log)
    await kvm.power_on(kvm.c5.port)
    await kvm.says('Wi-Fi startup failed', seen, 600)
    start = time.monotonic()
    expect('write', (await kvm.c5.tell(f'write-region 0x2000 {program}'))[:2], 'ok')
    await kvm.online(seen, 900)
    minutes = (time.monotonic() - start) / 60
    expect('press afterwards', await kvm.press(), 'pressed')
    expect('presses', (await w.lengths())[0], [500])
    return f'back on the network {minutes:.0f} minutes later'


async def restart_at_press(w):
    """The Mini loses its power right after a press, as a computer that switches on may cause it, or in a long one."""
    await w.fill(1, 1)
    kvm, board = w.kvms[0], w.boards[0]
    expect('pairing', await kvm.pair(board.id, board), 'paired')
    during = w.number % 2
    shown = {'extensionId': 'atx-power'}  # what the owner's first tap in the menu does; it has to stay
    expect('panel', 'error' in await asyncio.to_thread(kvm.call, 'setActiveExtension', **shown), False)
    expect('answer', await kvm.ask(f'PRESS power-{"long" if during else "short"}'), 'ok')
    number = (await kvm.view())['presses']
    if during:
        while not any('@RELAY 1' in text for _, text in board.log):
            await asyncio.sleep(0.05)
        await asyncio.sleep(w.random.uniform(0, 9))
    else:
        expect('press', (await kvm.idle())['lastPress'], 'pressed')
    await w.restart(kvm)
    view = await kvm.view()
    expect('after the restart', (view['phase'], view['lastPress']), ('idle', 'unclear' if during else 'pressed'))
    expect('number of the press', view['presses'], number)
    expect('panel after the restart', (await asyncio.to_thread(kvm.call, 'getActiveExtension'))['result'], shown['extensionId'])
    await asyncio.sleep(12)  # a long press goes on without the Mini
    expect('press afterwards', await kvm.press(), 'pressed')
    lengths = (await w.lengths())[0]
    expect('presses', lengths, [11000 if during else 500, 500])
    return f'{"in" if during else "after"} the press'


def main():
    kinds = sys.argv[4:6]
    RealWorld.real_kvm = 'sim' not in kinds[:1]
    RealWorld.real_board = 'sim' not in kinds[1:2]
    pairing.World = RealWorld
    vars(pairing).update({name: job for part in (rescue, network, endure) for name, job in vars(part).items()
                          if asyncio.iscoroutinefunction(job) and job.__module__ == part.__name__})
    vars(pairing).update(wifi_lost=wifi_lost, radio_chip_dies=radio_chip_dies,
                         radio_chip_late=radio_chip_late, restart_at_press=restart_at_press)
    pairing.PREFIX = 'real_'
    pairing.SECONDS.update(network.SECONDS, **endure.SECONDS, radio_chip_late=1200)  # the Mini waits ten minutes
    del sys.argv[4:]
    asyncio.run(pairing.main())


if __name__ == '__main__':
    main()
