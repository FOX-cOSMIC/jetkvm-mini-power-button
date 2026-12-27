"""A lossy Bluetooth LE radio between Bumble controllers.

Bumble's own link never loses anything. This one behaves like a real link
layer: a packet is repeated in every connection event until it gets through,
the board may only answer in an event in which it heard the KVM, and each side
drops the link when it hears nothing for the supervision time. Interval,
supervision time and listening share are the ones the program asked for.
"""
import asyncio
import random
import time

from bumble import hci, link, ll

CONNECTION_FAILED_TO_ESTABLISH = 0x3E
CONNECTION_TIMEOUT = 0x08
ENDED_HERE = 0x16


class Link:
    def __init__(self, central, peripheral, request):
        self.controllers = {'c': central, 'p': peripheral}
        self.addresses = {'c': request.initiator_address, 'p': request.advertiser_address}
        self.interval, self.supervision = request.interval * 0.00125, request.timeout * 0.01
        self.queue = {'c': [], 'p': []}  # packets sent by that side
        now = time.monotonic()
        self.heard = {'c': now, 'p': now}
        self.alive = {'c': True, 'p': peripheral is not None}
        self.events = 0
        self.established = {'c': False, 'p': False}  # each side needs one packet from the other


class Radio(link.LocalLink):
    def __init__(self, seed, loss=0.0):
        super().__init__()
        self.random = random.Random(seed)
        self.loss = loss
        self.links = []
        self.silent_until = 0.0
        self.pauses = None        # (mean gap s, length s): Wi-Fi takes the radio
        self.next_pause = 0.0
        self.on_central_data = None  # hook(data), called when the board receives data
        self.on_peripheral_data = None  # hook(data), called before the KVM receives data; True: it is lost
        self.strength = {}        # (receiver name, sender name) -> dBm, default -50
        self.senders = {}
        self.ghosts = 0
        self.taken = set()        # devices whose only connection somebody else holds

    # -- conditions ------------------------------------------------------
    def silence(self, seconds):
        self.silent_until = max(self.silent_until, time.monotonic() + seconds)

    def gets_through(self):
        now = time.monotonic()
        if self.pauses and now >= self.next_pause:
            gap, length = self.pauses
            if self.next_pause:
                self.silent_until = max(self.silent_until, now + length)
            self.next_pause = now + length + self.random.expovariate(1 / gap)
        return now >= self.silent_until and self.random.random() >= self.loss

    # -- advertising and connecting -------------------------------------
    def send_advertising_pdu(self, sender_controller, packet):
        loop = asyncio.get_running_loop()
        if isinstance(packet, ll.ConnectInd):
            target = next((c for c in self.controllers if c is not sender_controller and any(
                item.enabled and item.address == packet.advertiser_address
                for item in (c.le_legacy_advertiser, *c.advertising_sets.values()))), None)
            # a radio chip ignores a device that it still counts as connected
            known = any(item.alive['p'] and item.controllers['p'] is target and
                        item.addresses['c'] == packet.initiator_address for item in self.links)
            arrived = target is not None and target not in self.taken and not known and self.gets_through()
            new = Link(sender_controller, target if arrived else None, packet)
            if arrived and self.ghosts > 0:  # the board thinks it is connected, then nothing more comes
                self.ghosts -= 1
                self.silence(1.0)
            if arrived:
                target.on_ll_advertising_pdu(packet)
            self.links.append(new)
            loop.create_task(self._pump(new))
            return
        if sender_controller not in self.controllers:
            return  # no power any more
        self.senders[(bytes(packet.advertiser_address), packet.advertiser_address.is_public)] = sender_controller.name
        packet.scan_response = next(
            (item.scan_response_data for item in (sender_controller.le_legacy_advertiser,
                                                  *sender_controller.advertising_sets.values())
             if item.enabled and item.address == packet.advertiser_address), b'')
        for controller in list(self.controllers):
            if controller is not sender_controller and \
                    self.random.random() < self.duty(controller) and self.gets_through():
                loop.call_soon(controller.on_ll_advertising_pdu, packet)

    @staticmethod
    def duty(controller):
        """How much of the time the chip listens, as its program asked for."""
        wish = controller.pending_le_connection
        if hasattr(wish, 'scan_windows'):  # Bumble's own devices ask in the newer way
            return min(1.0, wish.scan_windows[0] / wish.scan_intervals[0])
        if wish is None and not controller.le_scan_enable:
            return 0.0
        wish = wish or controller
        return min(1.0, wish.le_scan_window / wish.le_scan_interval)

    def rssi(self, receiver, address):
        sender = self.senders.get((bytes(address), address.is_public))
        return self.strength.get((receiver.name, sender), -50) + self.random.randint(-4, 4)

    async def neighbours(self, count, per_second=200):
        """Other people's devices, half of them sending broken packets."""
        addresses = [hci.Address(self.random.randbytes(5) + b'\xc0', hci.AddressType.RANDOM_DEVICE) for _ in range(count)]
        while True:
            await asyncio.sleep(1 / per_second)
            address = self.random.choice(addresses)
            if self.random.random() < 0.5:
                data = bytes([2, 1, 6, 5, 9]) + self.random.randbytes(4)
            else:  # wrong lengths, our own ids cut short
                data = self.random.choice([
                    self.random.randbytes(self.random.randint(0, 31)),
                    bytes([31, 7]) + self.random.randbytes(6),
                    bytes([17, 7]) + bytes.fromhex('4f3e0d1c6b2f5e9d0a4f1e6c01005b7a') + bytes([6, 255, 255, 255, 80]),
                    bytes([4, 0x16, 0x3D, 0xFD, 0x48]), bytes([3, 0x16, 0x3D, 0xFD]), bytes([1, 0x16]), bytes([0, 0, 0])])
            packet = ll.AdvInd(address, data[:31])
            packet.scan_response = self.random.randbytes(self.random.randint(0, 31))
            for controller in list(self.controllers):
                if self.random.random() < self.duty(controller) and self.gets_through():
                    controller.on_ll_advertising_pdu(packet)

    # -- connected -------------------------------------------------------
    def _find(self, controller, peer_address):
        for item in self.links:
            for side, other in (('c', 'p'), ('p', 'c')):
                if item.controllers[side] is controller and item.addresses[other] == peer_address \
                        and item.alive[side]:
                    return item, side
        return None, None

    def send_acl_data(self, sender_controller, destination_address, transport, data):
        item, side = self._find(sender_controller, destination_address)
        if item:
            item.queue[side].append(('acl', transport, data))

    def send_ll_control_pdu(self, sender_address, receiver_address, packet):
        for item in self.links:
            for side, other in (('c', 'p'), ('p', 'c')):
                if item.addresses[side] == sender_address and item.addresses[other] == receiver_address \
                        and item.alive[side]:
                    item.queue[side].append(('ctl', None, packet))
                    return

    def power_off(self, controller):
        """The device loses power: it vanishes without a word."""
        self.controllers.discard(controller)
        for item in self.links:
            for side in ('c', 'p'):
                if item.controllers[side] is controller:
                    self._forget(item, side)

    def lose_links(self, controller):
        """The device notices at once that its links are over. The other side finds out in its own time."""
        for item in self.links:
            for side in ('c', 'p'):
                if item.controllers[side] is controller and item.alive[side]:
                    self._drop(item, side, CONNECTION_TIMEOUT)

    def _deliver(self, item, side):
        """One packet travels from `side` to the other side. True: it was heard there."""
        other = 'p' if side == 'c' else 'c'
        if item.controllers[side] is None or not self.gets_through():
            return False
        item.heard[other] = time.monotonic()
        if not item.queue[side] or not item.alive[other]:
            return item.alive[other]
        if side == 'p' and self.on_peripheral_data and item.queue[side][0][0] == 'acl' \
                and self.on_peripheral_data(item.queue[side][0][2]):
            return True
        kind, transport, payload = item.queue[side].pop(0)
        target = item.controllers[other]
        if kind == 'acl':
            target.on_link_acl_data(item.addresses[side], transport, payload)
            if side == 'c' and self.on_central_data:
                self.on_central_data(payload)
        else:
            target.on_ll_control_pdu(item.addresses[side], payload)
            if isinstance(payload, ll.TerminateInd):  # the farewell has arrived: only now both are free
                self._forget(item, other)
                self._drop(item, side, ENDED_HERE)
        return True

    def reset(self, controller):
        """The program resets its radio chip, which forgets its links without a word."""
        for item in self.links:
            for side in ('c', 'p'):
                if item.controllers[side] is controller:
                    self._forget(item, side)

    @staticmethod
    def _forget(item, side):
        """From now on this side neither hears nor sends anything on the link."""
        item.alive[side] = False
        item.queue[side].clear()
        item.controllers[side] = None

    def _drop(self, item, side, reason):
        controller = item.controllers[side]
        self._forget(item, side)
        other = 'p' if side == 'c' else 'c'
        connection = controller and controller.le_connections.get(item.addresses[other])
        if connection:
            controller.on_le_disconnected(connection, reason)

    async def _pump(self, item):
        while any(item.alive.values()):
            await asyncio.sleep(item.interval)
            item.events += 1
            before = dict(item.heard)
            if self._deliver(item, 'c'):
                self._deliver(item, 'p')
            for side in ('c', 'p'):
                item.established[side] |= item.heard[side] != before[side]
                if item.alive[side] and not item.established[side] and item.events >= 6:
                    self._drop(item, side, CONNECTION_FAILED_TO_ESTABLISH)
            now = time.monotonic()
            for side in ('c', 'p'):
                if item.alive[side] and now - item.heard[side] > item.supervision:
                    self._drop(item, side, CONNECTION_TIMEOUT)
        self.links.remove(item)
