"""A stranger's phone near the relay board."""
import asyncio, hashlib, hmac, os, struct, sys
from bumble import hci
from bumble.core import UUID, ProtocolError
from bumble.device import Device, Peer
from bumble.host import Host
from chips import PRESS_MS, SLACK_MS, Chip, VirtualChip, relay_presses
from paths import RUN
from radio import Radio

BOARD_ADDRESS = 'D0:00:00:00:00:02'
KEY = os.urandom(16)
IMAGE = os.environ.get('PB_BOARD', f'{RUN}/board.bin')
SERVICE, COMMAND, STATUS, NEW_KEY = (UUID(f'7a5b000{n}-6c1e-4f0a-9d5e-2f6b1c0d3e4f') for n in (1, 2, 3, 4))
results = []

def message(nonce, op=1, hold=500, identity=None, key=KEY):
    head = struct.pack('<BBHQ', 1, op, hold, identity or int.from_bytes(os.urandom(7), 'little') | 1)
    return head + hmac.new(key, b'PB1' + struct.pack('<Q', nonce) + head, hashlib.sha256).digest()[:8]

def check(name, ok, detail=''):
    results.append(ok); print(('ok    ' if ok else 'FAILED'), name, detail)

async def main():
    radio = Radio('attack')
    board = Chip('board', IMAGE, radio, BOARD_ADDRESS)
    await board.start()
    phone_chip = VirtualChip('phone', link=radio, public_address='D0:00:00:00:00:09')
    host = Host(); host.controller = phone_chip
    phone = Device('Phone', address=hci.Address('D0:00:00:00:00:09', hci.AddressType.PUBLIC_DEVICE), host=host)
    await phone.power_on()
    async def connect():
        link = await phone.connect(hci.Address(BOARD_ADDRESS, hci.AddressType.PUBLIC_DEVICE), own_address_type=hci.OwnAddressType.PUBLIC)
        peer = Peer(link)
        await peer.discover_services([SERVICE]); service = peer.get_services_by_uuid(SERVICE)[0]
        await peer.discover_characteristics([COMMAND, STATUS, NEW_KEY], service)
        return link, *(service.get_characteristics_by_uuid(u)[0] for u in (COMMAND, STATUS, NEW_KEY))
    # this test plays the KVM and pairs itself, so that it knows the real key
    link, command, status, new_key = await connect()
    await board.hold()
    await link.pair()
    await new_key.write_value(KEY, with_response=True)
    await command.write_value(message(struct.unpack('<Q', (await status.read_value())[2:10])[0], op=3), with_response=True)
    await link.disconnect(); await asyncio.sleep(0.5)
    link, command, status, new_key = await connect()  # the board closes every connection after 20 s

    async def nonce(): return struct.unpack('<Q', (await status.read_value())[2:10])[0]
    async def attempt(name, data, expected, count):
        since, error = len(board.log), 0
        try: await command.write_value(data, with_response=True)
        except ProtocolError as e: error = e.error_code
        await asyncio.sleep(0.9)
        seen = relay_presses(board, since)
        check(name, error == expected and len(seen) == count and all(abs(ms - PRESS_MS['power-short']) <= SLACK_MS for ms in seen),
              f'answer 0x{error:02x}, presses {seen}')

    await attempt('wrong key', message(await nonce(), key=os.urandom(16)), 0x80, 0)
    await attempt('random data', os.urandom(20), 0x80, 0)
    await attempt('too short', b'\x01\x01', 0x82, 0)
    await attempt('hold too long (60 s)', message(await nonce(), hold=60000), 0x82, 0)
    good = message(await nonce())
    await attempt('valid command', good, 0, 1)
    await asyncio.sleep(2.2)
    await attempt('recorded command, sent again', good, 0x80, 0)
    other = message(await nonce())
    await attempt('new valid command', other, 0, 1)
    await link.disconnect(); await asyncio.sleep(2.5)
    link, command, status, new_key = await connect()
    lost = message(await nonce())  # signed for this connection, recorded by a stranger, never arrived
    await link.disconnect(); await asyncio.sleep(0.5)
    link, command, status, new_key = await connect()
    await attempt('lost command, sent later by a stranger', lost, 0x80, 0)
    await attempt('new valid command afterwards', message(await nonce()), 0, 1)
    await attempt('second command right afterwards', message(await nonce()), 0x81, 0)
    check('the board kept running', not board.trouble(), board.trouble())
    await board.close()
    print(f'{sum(results)} of {len(results)} passed')
    sys.exit(0 if all(results) else 1)

if __name__ == '__main__': asyncio.run(main())
