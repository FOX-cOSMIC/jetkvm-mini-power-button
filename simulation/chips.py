"""Starts emulated ESP32-C3 chips and connects their serial lines."""
import asyncio
import atexit
import contextlib
import json
import os
import re
import shutil
import signal
import sys
import tempfile
import time

from bumble import hci, ll
from bumble.controller import Controller
from bumble.transport.common import StreamPacketSink, StreamPacketSource

from paths import REPO, WORK, tool

PRESS_MS = {'power-short': 500, 'power-long': 11000}
SLACK_MS = 60  # so much may a press differ from that
LAG_MS = 150  # and so much longer may it be: when this computer is busy and an emulated board stands still for 0.1 s
              # just as the relay should open, it opens that much later. It never makes a press shorter.


def fits(ms, wanted):
    """Whether a press of `ms` counts as one of the wanted length."""
    return -SLACK_MS <= ms - wanted <= LAG_MS


# what no log may contain unless the trial asked for it
CRASH = re.compile(r'Guru Meditation|assert failed|abort\(\)|the guard timer opened the relay|@WRONG|'
                   r'Task watchdog got triggered')

_running = set()


def _stop_all():
    for process in list(_running):
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass


atexit.register(_stop_all)
for number in (signal.SIGTERM, signal.SIGALRM):  # else the emulators would go on alone
    signal.signal(number, lambda *_: sys.exit(1))
QEMU = tool('qemu-riscv32/esp_develop_9.2.2_20261109/qemu/bin/qemu-system-riscv32')
GDB = tool('riscv32-esp-elf-gdb/*/riscv32-esp-elf-gdb/bin/riscv32-esp-elf-gdb-no-python')


async def emulator_stopped(chips):
    """(True, where) when an emulated chip hangs through no fault of our program:
    its clock tick has stopped, and it sleeps, or waits for its own software
    interrupt, or the emulator's serial Bluetooth driver, which no real board
    has, is caught in a list, or its log shows that the tick stood still before.
    Or the emulator's serial port keeps a command of the test to itself.
    Everything else counts as our bug."""
    hung = {chip.name: where for chip in chips if (where := await chip.frozen())}
    def harmless(tick, calls):
        return tick == 'stopped' and (
            calls[0] in ('esp_cpu_wait_for_intr', 'vPortYield', 'crosscore_int_ll_get_state', Chip.LOG, Chip.SERIAL, Chip.LINK) or
            calls[0] == 'vListInsert' and 'hci_uart_rx_task' in calls)
    return bool(hung) and all(harmless(*where) for where in hung.values()), hung or ''


class Unexpected(AssertionError):
    """A result that differs. Nothing going on any more can be a stopped emulator; a wrong count never."""
    NO_CONTACT = {'', 'not-found', 'not-ready', 'nothing-found', 'not-reached', 'not-pressed', 'unclear'}

    def __init__(self, what, got, wanted):
        super().__init__(f'{what}: {got!r} instead of {wanted!r}')
        self.excusable = isinstance(got, str) and got in self.NO_CONTACT


def expect(what, got, wanted):
    if got != wanted:
        raise Unexpected(what, got, wanted)


def excusable(error):
    return isinstance(error, (TimeoutError, ConnectionError)) or getattr(error, 'excusable', False)


class Loss:
    """Swallows some packets on the way between a program and its radio chip, once.

    way: 'to' or 'from' the radio chip. first, many: which ones, counted from now on. only: count
    this kind alone. Reports about devices in the room never count, there are hundreds of them."""
    def __init__(self, way, first, many=1, only=''):
        self.way, self.first, self.many, self.only = way, first, many, only
        self.count, self.names = 0, []

    def takes(self, way, packet):
        name = getattr(packet, 'name', 'data')
        if way != self.way or self.only not in name or name == 'HCI_LE_ADVERTISING_REPORT_EVENT':
            return False
        self.count += 1
        if not self.first <= self.count < self.first + self.many:
            return False
        if name == 'HCI_COMMAND_COMPLETE_EVENT':
            name = f'answer to {hci.HCI_Command.command_name(packet.command_opcode)}'
        self.names.append(name.removeprefix('HCI_'))
        return True


class VirtualChip(Controller):
    """Bumble's controller, more like a real one where our programs would notice."""
    loss = None
    deaf = None  # 'for good': the radio chip has crashed and says nothing; 'until reset': until HCI Reset
    stubborn = False  # True: swallows a cancelled connection attempt, as plain Bumble does
    version_after = 0.1  # seconds until the other side has said which version it speaks
    new_handles = False  # True: never gives the number of a closed connection to a new one
    handle = 0

    def on_packet(self, packet):
        if self.loss and self.loss.takes('to', hci.HCI_Packet.from_bytes(packet)):
            return
        if self.deaf == 'until reset' and packet[:3] == b'\x01\x03\x0c':
            self.deaf = None
        if not self.deaf:
            super().on_packet(packet)

    def send_hci_packet(self, packet):
        if not self.deaf and not (self.loss and self.loss.takes('from', packet)):
            super().send_hci_packet(packet)

    def allocate_connection_handle(self):
        self.handle = self.handle + 1 if self.new_handles else super().allocate_connection_handle()
        return self.handle

    def go_quiet(self):
        """Off the air: no links, no search, not visible. Nobody is told."""
        self.pending_le_connection = None
        self.le_connections.clear()
        self.le_scan_enable = False
        self.le_legacy_advertiser.stop()
        self.link.reset(self)

    def crash(self, deaf='for good'):
        self.go_quiet()
        self.deaf = deaf

    def on_hci_reset_command(self, command):
        self.go_quiet()
        return super().on_hci_reset_command(command)

    def on_hci_read_remote_version_information_command(self, command):
        self._send_hci_command_status(hci.HCI_COMMAND_STATUS_PENDING, command.op_code)
        def answer():
            if self.find_le_connection_by_handle(command.connection_handle):
                self.send_hci_packet(hci.HCI_Read_Remote_Version_Information_Complete_Event(
                    status=0, connection_handle=command.connection_handle, version=13,
                    manufacturer_name=0x02E5, subversion=0))
        asyncio.get_running_loop().call_later(self.version_after, answer)

    def on_hci_le_set_advertising_parameters_command(self, command):
        result = super().on_hci_le_set_advertising_parameters_command(command)
        self.le_legacy_advertiser.advertising_interval_min *= 0.625  # Bumble takes these units for milliseconds
        return result

    def on_hci_le_create_connection_command(self, command):
        command.connection_interval_min = command.connection_interval_max  # the chip may choose; the slower one is harder
        super().on_hci_le_create_connection_command(command)

    def on_hci_le_create_connection_cancel_command(self, command):
        pending = self.pending_le_connection
        if pending and not self.stubborn:
            self.pending_le_connection = None
            asyncio.get_running_loop().call_soon(self.send_hci_packet, hci.HCI_LE_Connection_Complete_Event(
                status=hci.HCI_ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR, connection_handle=0,
                role=hci.Role.CENTRAL, peer_address_type=pending.peer_address.address_type,
                peer_address=pending.peer_address, connection_interval=0, peripheral_latency=0,
                supervision_timeout=0, central_clock_accuracy=0))
        return super().on_hci_le_create_connection_cancel_command(command)

    def on_hci_disconnect_command(self, command):
        """Bumble hangs up at once. A real chip first tells the other side, see Radio._deliver."""
        link = self.find_le_connection_by_handle(command.connection_handle)
        self._send_hci_command_status(
            hci.HCI_COMMAND_STATUS_PENDING if link else hci.HCI_ErrorCode.UNKNOWN_CONNECTION_IDENTIFIER_ERROR, command.op_code)
        if link:
            link.send_ll_control_pdu(ll.TerminateInd(command.reason))

    def on_hci_le_set_scan_enable_command(self, command):
        self.reported = set()  # the duplicate filter starts afresh
        return super().on_hci_le_set_scan_enable_command(command)

    def on_advertising_pdu(self, pdu):
        """Bumble sends the advertisement twice; a real chip asks for the scan response."""
        if self.le_scan_enable:
            Report = hci.HCI_LE_Advertising_Report_Event
            parts = [(Report.EventType.ADV_IND, pdu.data)]
            if self.le_scan_type == 1 and self.link.gets_through() and self.link.gets_through():
                parts.append((Report.EventType.SCAN_RSP, getattr(pdu, 'scan_response', b'')))
            for kind, data in parts:
                key = (kind, bytes(pdu.advertiser_address), pdu.advertiser_address.is_public)
                if self.filter_duplicates and key in self.reported:
                    continue
                self.reported.add(key)
                self.send_hci_packet(Report([Report.Report(
                    event_type=kind, address_type=pdu.advertiser_address.address_type,
                    address=pdu.advertiser_address, data=bytes(data),
                    rssi=self.link.rssi(self, pdu.advertiser_address))]))
        pending = self.pending_le_connection
        if pending and pending.peer_address == pdu.advertiser_address:
            self.create_le_connection(pdu.advertiser_address)


class HciPort(StreamPacketSource):
    """The chip's Bluetooth serial line."""
    def __init__(self, ready):
        super().__init__()
        self.ready = ready
        self.transport = None
        self.early = []  # what the chip said before its radio chip was plugged in here

    def data_received(self, data):
        if self.early is None:
            super().data_received(data)
        else:
            self.early.append(data)

    def plugged_in(self):
        early, self.early = self.early, None
        for data in early:
            super().data_received(data)

    def connection_made(self, transport):
        self.transport = transport
        self.ready.set()

    def connection_lost(self, exc):
        self.transport = None


class Chip:
    may_restart = 0  # so often may the program start again by itself in this trial
    may_say = ()     # words from CRASH that this trial wants to see

    def __init__(self, name, image, radio, address):
        self.name, self.radio, self.address = name, radio, address
        self.elf = image.replace('.bin', '.elf')
        if not os.path.exists(self.elf):
            self.elf = f"{WORK}/build/{'kvm-sim/pb_kvm_sim' if name.startswith('kvm') else 'board-sim/pb_board'}.elf"
        self.folder = tempfile.mkdtemp(prefix='pb')
        self.flash = f'{self.folder}/flash.bin'
        self.efuse = f'{self.folder}/efuse.bin'
        shutil.copyfile(image, self.flash)
        shutil.copyfile(f'{REPO}/simulation/efuse_c3.bin', self.efuse)
        self.lines = asyncio.Queue()
        self.log = []
        self.process = None
        self.controller = None
        self.boots = 0
        self.holding = None
        self.stubborn = False
        self.deaf = None
        self.beat = 0.0
        self.silent = asyncio.Event()  # the console has said its last word

    LOG = 'two lines with the same time'
    SERIAL = 'a command stuck in the serial port'
    LINK = 'the link between the two chips of the Mini'

    def stood_still(self):
        """Whether the clock tick stopped for seconds while the chip's timers went on, which happens in the emulator
        only: two lines of the log then carry the same time. The board restarts itself over it after a while."""
        time_, since = None, 0
        for at, text in self.log:
            match = re.match(r'[IWE] \((\d+)\)', text)
            if match and match[1] == time_ and at - since > 3:
                return True
            if match and match[1] != time_:
                time_, since = match[1], at
            elif 'ESP-ROM' in text or '@OFF' in text:
                time_ = None
        return False

    async def frozen(self):
        """None, or where the emulated chip hangs when its clock tick has stopped."""
        if self.stood_still():
            return 'stopped', [self.LOG]
        if self.process is None or self.process.returncode is not None:
            return None
        if time.monotonic() - self.beat < 3.5:
            return ('stopped', [self.SERIAL]) if await self.command_stuck() else None
        first = re.search(r'TICK (\d+)', await self.ask_gdb('printf "TICK %u\\n", (unsigned)xTickCount'))
        await asyncio.sleep(1.5)
        text = await self.ask_gdb('printf "TICK %u\\n", (unsigned)xTickCount', 'bt 12')
        second = re.search(r'TICK (\d+)', text)
        calls = re.findall(r'(?:in |#0 +)(\w+) \(', text) or [text[-200:]]
        return ('stopped' if first and second and first[1] == second[1] else 'runs'), calls

    async def command_stuck(self):
        """Whether a command lies in the emulator's serial port, the interrupt that announces it is
        switched on, and it does not come. That happens in about two of a thousand starts."""
        for wait in (0.5, 0):
            text = await self.ask_gdb('printf "PORT %u %u %u\\n", *(unsigned *)0x6000001c & 0x3ff, '
                                      '*(unsigned *)0x60000004 & 0x101, *(unsigned *)0x6000000c & 0x100')
            port = re.search(r'PORT (\d+) (\d+) (\d+)', text)
            waiting, announced, wanted = map(int, port.groups()) if port else (0, 0, 0)
            if not waiting or announced or not wanted:
                return False
            await asyncio.sleep(wait)
        return True

    async def gdb(self, *commands):
        return await asyncio.create_subprocess_exec(
            GDB, '-batch', '-nx', self.elf, '-ex', f'target remote {self.folder}/g{self.boots}',
            *(part for command in commands for part in ('-ex', command)),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)

    async def ask_gdb(self, *commands):
        gdb = await self.gdb(*commands, 'detach')
        try:
            return (await asyncio.wait_for(gdb.communicate(), 25))[0].decode(errors='replace')
        except TimeoutError:
            gdb.kill()
            return 'gdb gets no answer'

    async def fail_at(self, place):
        """From now on the power fails when the program is about to run this: 'function' or 'function if ...'.
        The result is a task that ends then."""
        gdb = await self.gdb(f'break {place}', 'continue', 'kill')
        said = b''
        while b'Breakpoint 1 at' not in said:
            line = await asyncio.wait_for(gdb.stdout.readline(), 25)
            if not line:
                raise AssertionError(f'no stop at {place}: {said.decode(errors="replace")[-300:]}')
            said += line
        return asyncio.create_task(gdb.communicate())

    async def start(self):
        self.boots += 1
        console, hci_path = (f'{self.folder}/{kind}{self.boots}' for kind in ('u', 'h'))
        connected, hci_ready = asyncio.Event(), asyncio.Event()
        self.silent.set()

        async def on_console(reader, writer):
            self.silent.clear()
            self.console = writer
            connected.set()
            while line := await reader.readline():
                text = line.decode(errors='replace').strip()
                self.log.append((time.monotonic(), text))
                if '@BEAT' in text:
                    self.beat = self.log.pop()[0]
                    continue
                if '@RADIO 0' in text and self.controller:
                    self.controller.go_quiet()
                match = re.search(r'@(\w+)(.*)', text)
                if match:
                    self.lines.put_nowait((match[1], match[2].split(), time.monotonic()))
            self.silent.set()

        self.servers = [await asyncio.start_unix_server(on_console, console)]
        port = HciPort(hci_ready)
        self.servers.append(await asyncio.get_running_loop().create_unix_server(lambda: port, hci_path))
        command = [QEMU, '-M', 'esp32c3', '-nographic', '-monitor', 'none',
                   '-drive', f'file={self.flash},if=mtd,format=raw',
                   '-drive', f'file={self.efuse},if=none,format=raw,id=efuse',
                   '-global', 'driver=nvram.esp32c3.efuse,property=drive,value=efuse',
                   '-gdb', f'unix:{self.folder}/g{self.boots},server=on,wait=off', '-serial', f'unix:{console}',
                   '-serial', f'unix:{hci_path}', '-nic', 'none']
        self.process = await asyncio.create_subprocess_exec(
            *command, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _running.add(self.process)
        await asyncio.wait_for(asyncio.gather(connected.wait(), hci_ready.wait()), 20)
        self.controller = VirtualChip(self.name, host_source=port,
                                     host_sink=StreamPacketSink(port.transport), link=self.radio,
                                     public_address=self.address)
        self.controller.stubborn = self.stubborn
        self.controller.deaf = self.deaf
        port.plugged_in()
        await self.expect('READY', 60)

    async def expect(self, word, timeout):
        async with asyncio.timeout(timeout):
            while True:
                kind, values, at = await self.lines.get()
                if kind == word:
                    return values, at

    def hold(self, seconds=None):
        """Somebody holds the button on the relay board: until it blinks, as the README says, or for `seconds`. The board
        counts its own ticks and falls behind when this computer is busy; `hold_button` checks that 3 s are enough."""
        opened = lambda: sum('@WINDOW 1' in text for _, text in self.log)
        async def finger():
            before, start = opened(), time.monotonic()
            self.send('DOWN')
            if seconds:
                await asyncio.sleep(seconds)
            else:
                while opened() == before and time.monotonic() - start < 6:
                    await asyncio.sleep(0.1)
            self.send('UP')
        self.holding = asyncio.create_task(finger())
        return self.holding

    def open(self):
        """Whether the two minutes after a held button are running, by the board's own word."""
        words = [text for _, text in self.log if '@WINDOW' in text or 'ESP-ROM' in text]
        return bool(words) and '@WINDOW 1' in words[-1]

    def busy(self):
        """Whether the relay is closed."""
        words = [text for _, text in self.log if '@RELAY' in text or '@OFF' in text]
        return bool(words) and '@RELAY 1' in words[-1]

    def starts(self):
        """How often the program has started, by itself or not."""
        return sum('ESP-ROM' in text for _, text in self.log)

    def trouble(self):
        """What must not have happened in this trial: a restart nobody asked for, a crash, the last safety net."""
        restarts = self.starts() - 1 - sum('@OFF' in text for _, text in self.log)
        found = [text for _, text in self.log if CRASH.search(text) and not any(word in text for word in self.may_say)]
        if restarts > self.may_restart and not self.stood_still():
            found.append(f'{restarts} restarts by itself')
        return f'{self.name}: {"; ".join(found)}' if found else ''

    def send(self, text):
        self.console.write(text.encode() + b'\n')

    async def power_off(self):
        if self.controller:
            self.radio.power_off(self.controller)
            self.controller = None
        if self.process and self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.process.kill()
            await self.process.wait()
        _running.discard(self.process)
        await asyncio.wait_for(self.silent.wait(), 10)
        for server in self.servers:
            server.close()

    async def close(self):
        await self.power_off()
        shutil.rmtree(self.folder)


class Kvm(Chip):
    """What the panel does: ask, look, wait."""
    known = frozenset()  # boards it has a key for: it may show them as ready without a held button
    taps = 0  # that it has accepted, or has not answered yet

    async def ask(self, text):
        self.taps += text.startswith('PRESS')
        self.send(text)
        values, _ = await self.expect('ANSWER', 40)
        answer = ' '.join(values)
        self.taps -= text.startswith('PRESS') and answer != 'ok'
        return answer

    async def view(self):
        self.send('VIEW')
        values, _ = await self.expect('VIEW', 20)
        return json.loads(' '.join(values))

    async def until(self, done, timeout):
        """Looks twice a second, like the panel."""
        end = time.monotonic() + timeout
        while True:
            view = await self.view()
            if done(view) or time.monotonic() > end:
                return view
            await asyncio.sleep(0.5)

    async def idle(self, timeout=100):
        return await self.until(lambda v: v['phase'] == 'idle', timeout)

    def report(self, what):
        """The last line the firmware logged about a press or a pairing."""
        for _, text in reversed(self.log):
            if match := re.search(rf'{what} (result=.*)', text):
                return {k: int(v) for k, v in (item.split('=') for item in match[1].split() if '=' in item and item.split('=')[1].lstrip('-').isdigit())}
        return {}

    async def press(self, action='power-short', patience=100):
        before = (await self.view())['presses']
        answer = await self.ask(f'PRESS {action}')
        view = await self.view()
        expect('accepted presses', view['presses'] - before, int(answer == 'ok'))
        if answer != 'ok':
            return answer
        expect('says at once that it presses', view['phase'] == 'pressing' or view['lastPress'] != '', True)
        return (await self.idle(patience))['lastPress']

    def listed(self, view, address):
        return next((f for f in view['found'] if f['id'] == address), None)

    async def tap(self, address):
        """Taps an entry of the list and waits for the outcome."""
        answer = await self.ask(f'PAIR {address}')
        if answer != 'ok':
            return answer
        self.known = {*self.known, address}
        return (await self.idle())['lastSetup']

    async def pair(self, address, board=None, search=True):
        """What the owner does: search, see the entry, hold the button on the board when the KVM asks for it, tap."""
        state = lambda view: (self.listed(view, address) or {}).get('state')
        view = await self.view()
        if search:
            answer = await self.ask('SEARCH')
            if answer != 'ok':
                return answer
            view = await self.until(lambda v: v['phase'] == 'idle' or state(v), 125)
            if not state(view):
                return 'not-found'
        if board and state(view) == 'ready' and not (board.open() or address in self.known):
            return 'open without a held button'
        if board and state(view) == 'hold-button':
            board.hold()
            view = await self.until(lambda v: v['phase'] == 'idle' or state(v) == 'ready', 125)
            if state(view) != 'ready':
                return 'not-ready'
        had_key = address in self.known
        answer = await self.tap(address)
        if board and answer == 'hold-button' and had_key:  # but the board has another one by now
            await board.hold()
            answer = await self.tap(address)
        return answer


def relay_presses(board, since=0):
    """Press lengths in ms by the board's own clock, from line `since` of its log; -1 where the trial cut the power.
    A relay that closes and never opens again would hold the computer's power button for ever."""
    presses, closed = [], None
    for _, text in board.log[since:]:
        if '@RELAY 1' in text:
            expect('relay before it closes', 'open' if closed is None else 'closed', 'open')
            closed = int(text.split()[2])
        elif closed is not None and ('@RELAY 0' in text or '@OFF' in text):
            presses.append(int(text.split()[2]) - closed if '@RELAY 0' in text else -1)
            closed = None
    expect('relay', 'open' if closed is None else 'still closed', 'open')
    return presses
