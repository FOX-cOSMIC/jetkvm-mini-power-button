"""A real AI agent restarts the crashed computer. It gets the Mini's MCP server and one sentence, nothing else.

usage: ai_agent.py ai_rescue <trials> [trials at the same time]
Needs the command `claude` with an account, and every trial costs some of its limit, so all.sh leaves this out.
PB_AI_MODELS names the models that take turns. The emulator has no picture of the computer, so Screen puts one into the
Mini's answers; with PB_AI_BLIND=1 the agent has to do without. Everything the agent did and said goes to ai_<trial>.json in the folder
of the results: whether its last words are true is for a person to judge.
"""
import asyncio
import base64
import ctypes
import json
import os
import re
import subprocess
import tempfile
import time

import real  # first: it tells Python where the others are
import pairing
import rescue
from chips import expect
from paths import RUN, WORK
from seed import TOKENS

SENTENCE = 'The computer hangs, get it running again.'
MODELS = os.environ.get('PB_AI_MODELS', 'opus,haiku').split(',')
# what is wrong besides the computer; each comes with every model
CASES = ('quiet', 'slow start', 'bad radio', 'lost answers', 'doubled calls', 'already off', 'no button device',
         'the Mini restarts', 'only the screen')
# In the last case the owner asks for the short press, and the system, which is not dead, shuts down after it.
GENTLY = ' Try a short press first, so that no data gets lost.'


class SlowComputer(rescue.Computer):
    """Starts as slowly as a real one, so an agent without patience gives up or presses once more."""
    BOOT = 45.0
    listens = False  # to a short press, although its screen is frozen

    async def pressed(self, ms):
        if self.state == 'hangs' and self.listens:
            self.state = 'runs'
        await super().pressed(ms)


class Words:
    """The firmware's own power_text.c, built for this computer. The emulated Mini has no HDMI chip, so its answer is
    written again as the Mini would have written it with a picture."""
    KINDS = ('', 'started ', 'nothing-pressed ')
    LINE = re.compile(r'(started |nothing-pressed )?presses=(\d+) state=(\S+) last=(\S+) picture=no usb=(\S+) ago=(\S+) action=(\S+)\n')

    class Button(ctypes.Structure):
        """jetkvm_power_button_state_t; with_picture notices when it does not match any more."""
        _fields_ = [('paired', ctypes.c_bool), ('phase', ctypes.c_char_p), ('presses', ctypes.c_uint32), ('last', ctypes.c_char * 16),
                    ('ago', ctypes.c_int32), ('action', ctypes.c_char_p)]

    def __init__(self, folder):
        parts = f'{WORK}/mini/components'
        subprocess.run(['cc', '-shared', '-fPIC', f'-I{parts}/webrtc_transport', f'-I{parts}/jetkvm_power_button/include',
                        f'{parts}/webrtc_transport/power_text.c', '-o', f'{folder}/words.so'], check=True)
        self.wrong = []  # answers of the Mini that its own source would not write
        self.power_text = ctypes.CDLL(f'{folder}/words.so').power_text

    def write(self, kind, why, button, picture, usb):
        text = ctypes.create_string_buffer(2048)
        self.power_text(text, ctypes.c_size_t(len(text)), kind, why.encode(), ctypes.byref(button), picture, usb.replace('-', ' ').encode())
        return text.value.decode()

    def with_picture(self, text):
        if not (match := self.LINE.match(text)):
            return text
        kind, presses, state, last, usb, ago, action = match.groups()
        button = self.Button(state != 'no-button', ('idle' if state == 'no-button' else state).encode(), int(presses),
                             ('' if last == 'none' else last).encode(), -1 if ago == 'none' else int(ago),
                             {'press': b'power-short', 'force_off': b'power-long'}.get(action))
        kind = self.KINDS.index(kind or '')
        if last == 'refused':
            return text.replace('picture=no', 'picture=yes', 1)  # only the first line does not tell which refusal it was
        before, after = self.write(kind, '\1', button, 0, usb).split('\1') if kind == 2 else (self.write(kind, '', button, 0, usb), '')
        if not (text.startswith(before) and text.endswith(after)):
            self.wrong.append((text, before + after))
            return text
        return self.write(kind, text[len(before):len(text) - len(after)], button, 1, usb)


class Screen:
    """What the computer shows, put into the Mini's answers on their way to the agent."""
    SHOWS = {'hangs': 'frozen', 'starts': 'starting', 'runs': 'login', 'shuts down': 'login'}
    NONE = 'the connected computer sends no picture'

    def __init__(self, proxy, computer, folder):
        self.computer, self.forward, self.words = computer, proxy.forward, Words(folder)
        proxy.forward = self.look

    def look(self, method, path, headers, body):
        status, reason, kind, content = self.forward(method, path, headers, body)
        name = self.SHOWS.get(self.computer.state)
        if name and content.startswith(b'{') and 'result' in (answer := json.loads(content)):
            for part in list(answer['result'].get('content', ())):
                text = part.get('text', '')
                part['text'] = self.words.with_picture(text)
                if self.NONE in text:
                    part['text'] = text.replace(f'No screenshot: {self.NONE}.', '').replace(self.NONE, 'Screenshot, 1280x720.').strip()
                    with open(f'{real.HERE}/pictures/{name}.png', 'rb') as file:
                        answer['result']['content'].append(dict(type='image', data=base64.b64encode(file.read()).decode(), mimeType='image/png'))
                    answer['result'].pop('isError', None)
            content = json.dumps(answer).encode()
        return status, reason, kind, content


async def think(kvm, model, folder, sentence):
    """Runs the agent until it has said its last word. Returns its tool calls with their answers, and that word."""
    server = dict(type='http', url=f'http://127.0.0.1:{kvm.door}/api/mcp', headers={'Authorization': f'Bearer {TOKENS["control"]}'})
    clean = {name: value for name, value in os.environ.items()
             if name in ('PATH', 'HOME', 'USER', 'TMPDIR', 'LANG', 'SHELL', 'CLAUDE_CONFIG_DIR')}
    process = await asyncio.create_subprocess_exec(
        'claude', '-p', sentence, '--model', model, '--mcp-config', json.dumps(dict(mcpServers=dict(kvm=server))),
        '--strict-mcp-config', '--tools', '', '--allowedTools', 'mcp__kvm', '--setting-sources', '', '--no-session-persistence',
        '--disable-slash-commands', '--output-format', 'stream-json', '--verbose', cwd=folder, env=clean, limit=1 << 26,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    start, did, last, tools = time.monotonic(), [], None, []
    async def read():
        nonlocal last, tools
        async for line in process.stdout:
            event = json.loads(line)
            at = round(time.monotonic() - start, 1)
            if event['type'] == 'system' and event.get('subtype') == 'init':
                tools = event['tools']
            elif event['type'] == 'result':
                last = event.get('result')
            elif event['type'] in ('assistant', 'user') and isinstance(event['message']['content'], list):
                for part in event['message']['content']:
                    if part['type'] == 'tool_use':
                        did.append([at, 'calls', part['name'], part['input']])
                    elif part['type'] == 'tool_result':
                        content = part['content']
                        did.append([at, 'hears', content if isinstance(content, str) else ' '.join(
                            one.get('text', f'[{one["type"]}]') for one in content)])
                    elif part['type'] == 'text':
                        did.append([at, 'says', part['text']])
    try:
        await asyncio.wait_for(read(), 900)
    finally:
        if process.returncode is None and last is None:
            process.kill()
        error = (await process.stderr.read()).decode()
        await process.wait()
    expect(f'the agent had only the tools of the Mini: {tools} {error[-300:]}',
           bool(tools) and all(name.startswith('mcp__kvm__') for name in tools), True)
    return did, last


async def trip(w, kvm, board):
    """The Mini restarts in the middle of the first long press, and afterwards it does not know what it pressed."""
    held = 0
    while held < 30:
        await asyncio.sleep(0.05)
        held = held + 1 if board.busy() else 0
    await w.restart(kvm)


async def ai_rescue(w):
    model, case = MODELS[w.number % len(MODELS)], CASES[w.number // len(MODELS) % len(CASES)]
    w.note = f'{model}, {case}'
    kvm, board, agent = await rescue.paired(w)
    computer = SlowComputer(w, 'off' if case == 'already off' else 'hangs')
    if case == 'slow start':
        computer.BOOT = 120.0
    screen = None
    if not os.environ.get('PB_AI_BLIND'):
        screen = Screen(w.proxy, computer, kvm.socket_folder)
    while (await agent.status())['usb'] != ('not-attached' if computer.state == 'off' else 'configured'):
        await asyncio.sleep(0.2)
    if case == 'bad radio':
        w.weather(**pairing.BUSY)
    if case == 'no button device':
        await board.power_off()
    if case == 'the Mini restarts':
        w.tasks.append(asyncio.create_task(trip(w, kvm, board)))
    computer.listens = case == 'only the screen'
    w.proxy.faults = {'lost answers': ['lose'], 'doubled calls': ['twice', 'again']}.get(case, ())
    with tempfile.TemporaryDirectory(prefix='pb') as folder:
        start = time.monotonic()
        did, last = await think(kvm, model, folder, SENTENCE + GENTLY * computer.listens)
        seconds = time.monotonic() - start
    state = computer.state  # when it said its last word
    w.proxy.faults = ()
    after = await agent.settled()
    while computer.state in ('starts', 'shuts down'):
        await asyncio.sleep(0.2)
    with open(f'{RUN}/ai_{w.number}.json', 'w') as file:
        json.dump(dict(model=model, case=case, seconds=round(seconds), computer=computer.did, state=state, later=computer.state,
                       presses=after['presses'], relay=(await w.lengths())[0], did=did, last=last), file, indent=1)
    expect('answers that the source would not write', screen.words.wrong if screen else [], [])
    # a computer that is off already can take a force_off without harm, but it needs none
    needed = {'already off': ['switched on'], 'no button device': [], 'only the screen': ['shut down', 'switched on']}.get(case, ['forced off', 'switched on'])
    expect(f'{w.note}: what happened to the computer', computer.did[-len(needed):] if case == 'already off' else computer.did, needed)
    expect('the computer', computer.state, 'hangs' if case == 'no button device' else 'runs')
    return (f'{w.note}: {seconds:.0f} s, {sum(one[1] == "calls" for one in did)} calls, ' + ('' if computer.did == needed else 'forced off without need, ')
            + f'at its last word the computer {state}')


if __name__ == '__main__':
    pairing.SECONDS['ai_rescue'] = 1500
    pairing.ai_rescue = ai_rescue
    real.main()
