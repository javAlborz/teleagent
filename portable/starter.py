"""Start one new agent session in an existing tmux group. Runs as the owner of the sessions, one request per process.

systemd hands over one accepted connection as standard input and output. Only the session relay can open it.
The request names an agent, a group, a name and a first task. Folders and commands come from the configuration.
"""
import base64
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import time
import uuid

from inventory import check, encode
from owner import LABEL, NAME, OPERATION, plain

CONFIG = Path('/etc/teleagent-session-starter.json')
CLAUDE = Path.home() / '.claude/sessions'
TIMEOUT = 10


def tmux(*args):
    return subprocess.run(['tmux', *args], check=True, capture_output=True, text=True, timeout=5).stdout


def places(config):
    """Every group a session may go in, and every window name in use."""
    skip = {name.casefold() for name in config.get('exclude', [])}
    groups = [g for g in tmux('list-sessions', '-F', '#{session_name}').splitlines()
              if LABEL.fullmatch(g) and g.casefold() not in skip]
    names = {n for n in tmux('list-windows', '-a', '-F', '#{window_name}').splitlines() if LABEL.fullmatch(n)}
    return {'groups': groups[:64], 'names': sorted(names)[:256]}


def window(agent, group, name, session):
    """Open the window and return its id. The task is never on a command line, where other accounts could read it."""
    return tmux('new-window', '-d', '-P', '-F', '#{window_id}', '-t', f'={group}:', '-n', name,
                '-c', agent['folder'], *agent['window'], session).strip()


class Worker:
    """The few calls needed from a running Codex app server, over its private WebSocket."""
    def __init__(self, path):
        self.stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.stream.settimeout(TIMEOUT)
        self.stream.connect(path)
        same_owner(self.stream)
        self.file, self.count = self.stream.makefile('rb'), 0
        key = base64.b64encode(os.urandom(16)).decode()
        self.stream.sendall((f'GET /rpc HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                             f'Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\n\r\n').encode())
        head = b''
        while not head.endswith(b'\r\n\r\n'):
            line = self.file.readline(8192)
            check(line and len(head) < 8192)
            head += line
        accept = base64.b64encode(hashlib.sha1((key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest())
        check(head.startswith(b'HTTP/1.1 101 ') and accept in head)
        self.call('initialize', clientInfo={'name': 'teleagent_starter', 'version': '1'}, capabilities={'experimentalApi': True})
        self.write({'method': 'initialized'})

    def write(self, value, opcode=1):
        data, mask = value if opcode != 1 else encode(value), os.urandom(4)
        size = bytes([0x80 | len(data)]) if len(data) < 126 else b'\xfe' + struct.pack('!H', len(data))
        self.stream.sendall(bytes([0x80 | opcode]) + size + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def read(self):
        text = b''
        while True:
            flags, size = self.file.read(2)
            if size > 125:
                size, = struct.unpack('!H' if size == 126 else '!Q', self.file.read(2 if size == 126 else 8))
            check(size + len(text) <= 1 << 20)
            data = self.file.read(size)
            check(len(data) == size)
            if flags & 15 == 9:
                self.write(data, 10)
            elif flags & 15 in (0, 1):
                text += data
                if flags & 0x80:
                    return json.loads(text)
            else:
                check(flags & 15 == 10)

    def call(self, method, **params):
        self.count += 1
        self.write({'id': self.count, 'method': method, 'params': params})
        end = time.monotonic() + TIMEOUT
        while time.monotonic() < end:
            reply = self.read()
            if reply.get('id') == self.count and 'method' not in reply:
                check('error' not in reply)
                return reply['result']
        raise TimeoutError


def same_owner(stream, pid=None):
    peer, uid, _ = struct.unpack('3i', stream.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    check(uid == os.getuid() and pid in (None, peer))


def codex(agent, request, opened, handing):
    worker = Worker(agent['worker'])
    session = worker.call('thread/start', cwd=agent['folder'])['thread']['id']
    check(str(uuid.UUID(session)) == session)
    try:
        worker.call('thread/name/set', threadId=session, name=request['name'])
        opened.append(window(agent, request['group'], request['name'], session))
        handing()
    except Exception:
        with contextlib.suppress(Exception):
            worker.call('thread/archive', threadId=session)
        raise
    worker.call('turn/start', threadId=session, input=[{'type': 'text', 'text': request['message'], 'text_elements': []}])
    return session, 'accepted'


def claude(agent, request, opened, handing):
    session = str(uuid.uuid4())
    opened.append(window(agent, request['group'], request['name'], session))
    end = time.monotonic() + TIMEOUT
    # It registers itself once it listens. A question on its screen, such as trust in a folder, keeps it from that.
    while not (found := registered(session)):
        check(time.monotonic() < end)
        time.sleep(.2)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
        stream.settimeout(3)
        stream.connect(found['messagingSocketPath'])
        same_owner(stream, found['pid'])
        handing()
        stream.sendall(encode({'msgV': 1, 'msg_id': str(uuid.uuid4()), 'type': 'user', 'session_id': session, 'priority': 'next',
                               'message': {'role': 'user', 'content': request['message']}}) + b'\n')
    # Written to the session. That proves neither that it took the task nor that it finished.
    return session, 'submitted_unconfirmed'


def registered(session):
    for path in CLAUDE.glob('*.json'):
        with contextlib.suppress(OSError, ValueError, KeyError):
            record = json.loads(path.read_bytes())
            if record['sessionId'] == session and Path(record['messagingSocketPath']).is_socket():
                return record


def save(path, value):
    new = path.with_suffix('.new')
    with open(new, 'wb') as out:
        out.write(encode(value))
        out.flush()
        os.fsync(out.fileno())
    os.replace(new, path)


def start(config, request, state):
    """Start it once. A repeated operation only returns what became of the first."""
    path = state / request['operation']
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        return result(request, state)
    opened, handed = [], []
    try:
        now, agent = places(config), config[request['agent']]
        check(request['group'] in now['groups'])
        check(request['name'].casefold() not in [n.casefold() for n in now['names']])
        session, outcome = {'codex': codex, 'claude': claude}[request['agent']](agent, request, opened, lambda: handed.append(1))
        value = {'state': outcome, 'id': session}
    except Exception as error:
        print('start failed:', type(error).__name__, file=sys.stderr)
        value = {'state': 'outcome_unknown' if handed else 'refused'}
        if not handed:
            # The task never left. Leave no empty window behind.
            for name in opened:
                with contextlib.suppress(Exception):
                    tmux('kill-window', '-t', name)
    save(path, value)
    if value['state'] != 'refused':
        # Lets the host look for new sessions now instead of at its next regular time.
        (state / 'started').write_text(request['operation'])
    return value


def result(request, state):
    try:
        raw = (state / request['operation']).read_bytes()
    except FileNotFoundError:
        # The record is written before anything else happens.
        return {'state': 'refused'}
    return json.loads(raw) if raw else {'state': 'outcome_unknown'}


def answer(request, config, state):
    fields = {'places': set(), 'result': {'operation'}, 'start': {'operation', 'agent', 'group', 'name', 'message'}}
    check(type(request) is dict and set(request) == fields[request['action']] | {'action'})
    if request['action'] == 'places':
        return places(config)
    check(OPERATION.fullmatch(request['operation']))
    if request['action'] == 'result':
        return result(request, state)
    check(request['agent'] in ('codex', 'claude') and LABEL.fullmatch(request['group']) and NAME.fullmatch(request['name']))
    plain(request['message'])
    return start(config, request, state)


if __name__ == '__main__':
    check(os.geteuid() != 0)
    os.umask(0o077)
    line = sys.stdin.buffer.readline(32769)
    check(line.endswith(b'\n') and re.fullmatch(rb'[\x20-\x7e]+\n', line))
    value = answer(json.loads(line), json.loads(CONFIG.read_bytes()), Path(os.environ['STATE_DIRECTORY']))
    sys.stdout.buffer.write(encode(value) + b'\n')
    sys.stdout.buffer.flush()
