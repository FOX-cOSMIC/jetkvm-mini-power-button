"""Makes flash images for Espressif's emulator from the builds as they are.

usage: seed.py mini      the Mini: our firmware, a known test Wi-Fi, an API token for each role
       seed.py c5        the Mini's radio chip
       seed.py board     the relay board
Each writes run/real_<name>.bin.
The Wi-Fi is the emulator's own (myssid); the tokens are only for these images.
"""
import hashlib
import os
import struct
import subprocess
import sys
import tempfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from paths import RUN, WORK  # noqa: E402

TOKENS = {'admin': 'jk_' + '5a' * 24, 'control': 'jk_' + '6a' * 24, 'view': 'jk_' + '7a' * 24}
BUILDS = {'mini': (f'{WORK}/mini/build-wifi', 16 << 20), 'c5': (f'{WORK}/c5/src/slave/build', 4 << 20),
          'board': (f'{WORK}/build/board-real', 4 << 20)}
NVS_AT, NVS_SIZE = 0xC20000, 0x40000


def networks(name=b'myssid', password=b'mypassword'):
    """wifi_network_list_t with one network that was joined before."""
    one = struct.pack('<32sB64sBB', name, len(name), password, len(password), 1)
    assert len(one) == 99
    return struct.pack('<BB', 1, 1) + one + bytes(7 * 99)


def api_access():
    """api_record_t with one token for each role."""
    tokens = struct.pack('<BB6x', 1, len(TOKENS))
    for role, secret in TOKENS.items():
        token = struct.pack('<17s65s65sB32s', secret[-16:].encode(), role.encode(), b'Test',
                            ('view', 'control', 'admin').index(role) + 1, hashlib.sha256(secret.encode()).digest())
        tokens += token + bytes(-len(token) % 8) + struct.pack('<qq', 0, 0)
    tokens += bytes((16 - len(TOKENS)) * (len(tokens) - 8) // len(TOKENS))
    record = struct.pack('<II', 0x49504B4A, 1) + tokens
    return record + struct.pack('<I', zlib.crc32(record)) + bytes(4)


def nvs():
    with tempfile.TemporaryDirectory() as folder:
        rows = ['key,type,encoding,value']
        for space, key, data in (('wifi_prov', 'networks', networks()), ('jk_api', 'access', api_access())):
            with open(f'{folder}/{key}', 'wb') as file:
                file.write(data)
            rows += [f'{space},namespace,,', f'{key},file,binary,{folder}/{key}']
        with open(f'{folder}/nvs.csv', 'w') as file:
            file.write('\n'.join(rows) + '\n')
        subprocess.run([sys.executable, '-m', 'esp_idf_nvs_partition_gen', 'generate', f'{folder}/nvs.csv', f'{folder}/nvs.bin', hex(NVS_SIZE)], check=True, stdout=subprocess.DEVNULL)
        with open(f'{folder}/nvs.bin', 'rb') as file:
            return file.read()


def main():
    kind = sys.argv[1]
    out = f'{RUN}/real_{kind}.bin'
    build, size = BUILDS[kind]
    image = bytearray(b'\xff' * size)
    with open(f'{build}/flash_args') as file:
        parts = [line.split() for line in file if line.startswith('0x')]
    for at, name in parts:
        with open(os.path.join(build, name), 'rb') as file:
            data = file.read()
        image[int(at, 16):int(at, 16) + len(data)] = data
    if kind == 'mini':
        image[NVS_AT:NVS_AT + NVS_SIZE] = nvs()
    with open(out, 'wb') as file:
        file.write(image)
    print(out, len(image))


if __name__ == '__main__':
    main()
