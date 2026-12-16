"""Linux-only, local status observations. No send, resume or history operations."""
import asyncio
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import subprocess
import time

from inventory import check, validate

HOME = Path.home()
UID = os.getuid()
UUID = re.compile(r'[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}')


def eligible(cwd, roots, excluded):
    if not isinstance(cwd, str) or not cwd.startswith('/'):
        return False
    try:
        path = Path(cwd).resolve(strict=True)
        allowed = any((path == HOME if root == HOME else path.is_relative_to(root))
                      for root in roots)
        return (path.is_dir() and allowed
                and not any(path.is_relative_to(root) for root in excluded))
    except (OSError, RuntimeError, ValueError):
        return False


def process(pid, name):
    root = Path('/proc') / str(pid)
    meta = root.stat()
    exe = (root / 'exe').readlink()
    fields = (root / 'stat').read_text().rsplit(')', 1)[1].split()
    check(meta.st_uid == UID and exe.name == name and fields[0] not in ('X', 'Z'))
    return fields[19], exe, meta.st_ino


def listeners():
    result = {}
    for line in Path('/proc/net/unix').read_text().splitlines():
        fields = line.split(maxsplit=7)
        if len(fields) == 8 and fields[3:6] == ['00010000', '0001', '01'] and fields[7].startswith('/'):
            result['socket:[' + fields[6] + ']'] = Path(fields[7])
    return result


def sockets(pid, table):
    for fd in (Path('/proc') / str(pid) / 'fd').iterdir():
        try:
            path = table.get(os.readlink(fd))
            if path:
                meta = path.lstat()
                if meta.st_uid == UID and stat.S_ISSOCK(meta.st_mode) and not meta.st_mode & 0o022:
                    yield path
        except OSError:
            continue


def codex_workers(table):
    for root in Path('/proc').iterdir():
        if not root.name.isdigit():
            continue
        pid = int(root.name)
        try:
            identity = process(pid, 'codex')
            cmd = (root / 'cmdline').read_bytes().decode().strip('\0').split('\0')
            if len(cmd) < 3 or cmd[1] != 'app-server' or cmd[2] == 'daemon':
                continue
            urls = [cmd[i + 1] if arg == '--listen' else arg.split('=', 1)[1]
                    for i, arg in enumerate(cmd)
                    if arg == '--listen' or arg.startswith('--listen=')]
            if len(urls) != 1 or not urls[0].startswith('unix://'):
                continue
            for path in sockets(pid, table):
                if urls[0] == 'unix://' or Path(urls[0][7:]).resolve() == path:
                    yield pid, identity, path
        except (ValueError, OSError, IndexError, RuntimeError):
            continue


async def codex(pid, identity, path):
    import websockets
    async with websockets.unix_connect(str(path), open_timeout=2, close_timeout=1,
                                       max_size=2**20, max_queue=8) as ws:
        peer = ws.transport.get_extra_info('socket').getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        check(struct.unpack('3i', peer)[:2] == (pid, UID) and process(pid, 'codex') == identity)
        seq = 0

        async def rpc(method, params):
            nonlocal seq
            seq += 1
            await ws.send(json.dumps(dict(id=seq, method=method, params=params)))
            for _ in range(32):
                data = json.loads(await ws.recv())
                if data.get('id') == seq and 'method' not in data:
                    return data['result']
            raise ValueError('missing response')

        await rpc('initialize', {'clientInfo': {'name': 'teleagent-status', 'version': '1'},
                                 'capabilities': {'experimentalApi': True}})
        await ws.send('{"method":"initialized"}')
        page = await rpc('thread/loaded/list', {'limit': 64})
        check(not page.get('nextCursor') and len(page['data']) <= 64)
        rows = []
        for thread_id in page['data']:
            check(UUID.fullmatch(thread_id))
            thread = (await rpc('thread/read', {'threadId': thread_id, 'includeTurns': False}))['thread']
            check(thread['id'] == thread_id)
            status = thread['status']
            if status['type'] not in ('active', 'idle') or thread.get('canAcceptDirectInput') is not True:
                continue
            waiting = any(f in ('waitingOnApproval', 'waitingOnUserInput')
                          for f in status.get('activeFlags', []))
            state = 'waiting' if waiting else ('working' if status['type'] == 'active' else 'idle')
            rows.append(('codex', thread_id, thread['cwd'], state))
        check(process(pid, 'codex') == identity)
        return rows


def claude(table):
    registry = HOME / '.claude/sessions'
    for path in registry.glob('*.json'):
        if not path.stem.isdigit():
            continue
        try:
            pid = int(path.stem)
            identity = process(pid, 'claude')
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
                meta = os.fstat(stream.fileno())
                check(meta.st_uid == UID and stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1
                      and not meta.st_mode & 0o022 and meta.st_size <= 16384)
                data = json.loads(stream.read(16385))
            expected = Path(f'/run/user/{UID}/cc-socks/{pid}.sock')
            check(data['pid'] == pid and data['procStart'] == identity[0] and
                  data['kind'] == 'interactive' and data['peerProtocol'] == 1 and
                  data['messagingSocketPath'] == str(expected) and UUID.fullmatch(data['sessionId'])
                  and expected in sockets(pid, table) and process(pid, 'claude') == identity)
            yield ('claude', data['sessionId'], data['cwd'],
                   {'busy': 'working', 'idle': 'idle'}.get(data.get('status'), 'unknown'))
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            continue


def panes(raw, now):
    seen = set()
    for line in raw.splitlines():
        fields = line.split('|')
        if len(fields) != 5:
            continue
        pane, pid, provider, cwd, stamp = fields
        if provider not in ('codex', 'claude') or not pid.isdigit() or pane in seen:
            continue
        seen.add(pane)
        match = re.fullmatch(r'1:(\d+):(\d{10}):([01])([01])([01])', stamp)
        state, unread = 'unknown', False
        if match and match[1] == pid and 0 <= now - int(match[2]) <= 20:
            state = 'waiting' if match[3] == '1' else ('working' if match[4] == '1' else 'idle')
            unread = match[5] == '1'
        yield provider, pane, cwd, state, unread


async def discover(config, secret):
    roots = [Path(p) for p in config['workspaces']]
    excluded = [Path(p) for p in config['exclude']]
    result = []

    def add(source, provider, name, cwd, state, unread=False):
        if eligible(cwd, roots, excluded):
            data = (source + ':' + provider + ':' + name).encode()
            label = hmac.digest(bytes.fromhex(secret), data, hashlib.sha256).hex()[:12]
            result.append(dict(id=label, provider=provider, source=source, state=state, unread=unread))

    table = listeners()
    for row in claude(table):
        add('native', *row)
    workers = list(codex_workers(table))
    check(len(workers) <= 8)
    for worker in workers:
        for row in await asyncio.wait_for(codex(*worker), 5):
            add('native', *row)
    if config['tmux']:
        fmt = '#{pane_id}|#{pane_pid}|#{pane_current_command}|#{pane_current_path}|#{@ai-pane-status}'
        output = subprocess.run(['/usr/bin/tmux', 'list-panes', '-a', '-F', fmt],
                                capture_output=True, timeout=2, check=False)
        check(len(output.stdout) <= 65536)
        if not output.returncode:
            for row in panes(output.stdout.decode(), time.time()):
                add('window', *row)
    return validate(result)
