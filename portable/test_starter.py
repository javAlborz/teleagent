"""Starting sessions against a synthetic tmux, Codex server and Claude registry. No agent is ever run."""
import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import tempfile
import threading
import unittest
from unittest.mock import patch

import owner
import starter

OP = 'job_' + 'a' * 64
THREAD = '0193d1f6-db52-7543-85e3-f42eff66e0ae'


class CodexServer:
    """Speaks just enough of the app server's WebSocket. Every call is kept."""
    def __init__(self, path, broken=()):
        self.calls, self.broken = [], broken
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(str(path))
        self.server.listen()
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        stream, _ = self.server.accept()
        file, key = stream.makefile('rb'), b''
        while (line := file.readline()) != b'\r\n':
            if line.lower().startswith(b'sec-websocket-key: '):
                key = line.split()[1]
        accept = base64.b64encode(hashlib.sha1(key + b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest())
        stream.sendall(b'HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: ' + accept + b'\r\n\r\n')
        while head := file.read(2):
            size = head[1] & 127
            if size == 126:
                size, = struct.unpack('!H', file.read(2))
            mask, data = file.read(4), file.read(size)
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if head[0] & 15 != 1:
                self.calls.append(('pong', data))
                continue
            request = json.loads(data)
            self.calls.append((request['method'], request.get('params')))
            if 'id' not in request:
                continue
            if request['method'] in self.broken:
                stream.close()
                file.close()
                return
            reply = {'thread': {'id': THREAD}} if request['method'] == 'thread/start' else {}
            # A ping, a notice, and an answer in two pieces, as a server may send them.
            stream.sendall(b'\x89\x02hi' + self.text({'method': 'notice', 'params': {}}))
            whole = json.dumps({'id': request['id'], 'result': dict(reply, pad='x' * 300)}).encode()
            stream.sendall(b'\x01\x03' + whole[:3] + b'\x80' + b'\x7e' + struct.pack('!H', len(whole) - 3) + whole[3:])

    @staticmethod
    def text(value):
        data = json.dumps(value).encode()
        return bytes([0x81, len(data)]) + data


class Starter(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / 'state'
        self.state.mkdir()
        self.config = {'exclude': ['Private'],
                       'codex': {'folder': '/work', 'worker': str(self.root / 'codex.sock'), 'window': ['run-codex']},
                       'claude': {'folder': '/work', 'window': ['run-claude']}}
        self.commands, self.opening = [], lambda args: None
        self.addCleanup(patch.stopall)
        patch.object(starter, 'tmux', self.tmux).start()
        patch.object(starter, 'CLAUDE', self.root).start()
        patch.object(starter, 'TIMEOUT', 1).start()

    def tmux(self, *args):
        self.commands.append(args)
        if args[0] == 'list-sessions':
            return 'garden\nprivate\ninfra main\nbad:$(name)\n'
        if args[0] == 'list-windows':
            return 'spark\nshell\nshell\n'
        if args[0] == 'new-window':
            self.opening(args)
            return '@7\n'
        return ''

    def ask(self, action='start', **fields):
        request = dict(action=action)
        if action != 'places':
            request['operation'] = OP
        if action == 'start':
            request.update(agent='codex', group='garden', name='umbra', message='Run the tests. Do not deploy.')
        return starter.answer(dict(request, **fields), self.config, self.state)

    def windows(self):
        return [a for a in self.commands if a[0] in ('new-window', 'kill-window')]

    def test_places_leave_out_excluded_and_odd_names(self):
        self.assertEqual(self.ask('places'), {'groups': ['garden', 'infra main'], 'names': ['shell', 'spark']})

    def test_codex_starts_once_on_the_shared_server(self):
        server = CodexServer(self.root / 'codex.sock')
        # The window exists before the task leaves, and the task is on no command line.
        self.opening = lambda args: self.assertNotIn('turn/start', [name for name, _ in server.calls])
        first = self.ask()
        self.assertEqual(first, {'state': 'accepted', 'id': THREAD})
        self.assertEqual([c for c in server.calls if c[0] not in ('pong', 'initialize', 'initialized')], [
            ('thread/start', {'cwd': '/work'}), ('thread/name/set', {'threadId': THREAD, 'name': 'umbra'}),
            ('turn/start', {'threadId': THREAD, 'input': [
                {'type': 'text', 'text': 'Run the tests. Do not deploy.', 'text_elements': []}]})])
        self.assertIn(('pong', b'hi'), server.calls)
        self.assertEqual(self.windows(), [('new-window', '-d', '-P', '-F', '#{window_id}', '-t', '=garden:', '-n', 'umbra',
                                           '-c', '/work', 'run-codex', THREAD)])
        self.assertEqual((self.state / 'started').read_text(), OP)
        # The same operation again, even with other words, only tells what became of it.
        self.assertEqual(self.ask(message='Something else.'), first)
        self.assertEqual(self.ask('result'), first)
        self.assertEqual(len(self.windows()), 1)
        # No record holds the task.
        self.assertNotIn(b'tests', b''.join(p.read_bytes() for p in self.state.iterdir()))

    def test_a_failure_before_the_task_leaves_is_refused_and_leaves_nothing_behind(self):
        self.assertEqual(self.ask(), {'state': 'refused'})
        self.assertFalse(self.windows())
        server = CodexServer(self.root / 'codex.sock')

        def fail(args):
            raise OSError
        self.opening = fail
        self.assertEqual(self.ask(operation='job_' + 'b' * 64), {'state': 'refused'})
        self.assertEqual([name for name, _ in server.calls if name != 'pong'][-1], 'thread/archive')
        self.assertNotIn('turn/start', [name for name, _ in server.calls])
        self.assertFalse((self.state / 'started').exists())
        # Claude opens but never listens, for example because it asks something on its screen.
        self.opening = lambda args: None
        self.assertEqual(self.ask(operation='job_' + 'c' * 64, agent='claude'), {'state': 'refused'})
        self.assertEqual(self.windows()[-1], ('kill-window', '-t', '@7'))

    def test_a_failure_after_the_task_left_is_unknown_and_keeps_the_window(self):
        CodexServer(self.root / 'codex.sock', broken=('turn/start',))
        self.assertEqual(self.ask(), {'state': 'outcome_unknown'})
        self.assertEqual(self.ask('result'), {'state': 'outcome_unknown'})
        self.assertEqual([a[0] for a in self.windows()], ['new-window'])

    def test_a_crash_midway_is_unknown(self):
        (self.state / OP).touch()
        self.assertEqual(self.ask('result'), {'state': 'outcome_unknown'})
        self.assertEqual(self.ask(), {'state': 'outcome_unknown'})
        self.assertFalse(self.windows())
        # Nothing was recorded, so nothing was begun.
        self.assertEqual(self.ask('result', operation='job_' + 'b' * 64), {'state': 'refused'})

    def test_claude_gets_its_task_over_its_own_socket(self):
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(str(self.root / 'claude.sock'))
        listener.listen()

        def register(args):
            (self.root / 'other.json').write_text('{}')
            (self.root / '1.json').write_text(json.dumps(dict(
                sessionId=args[-1], pid=os.getpid(), messagingSocketPath=str(self.root / 'claude.sock'))))
        self.opening = register
        found = self.ask(agent='claude')
        # Written to the session is not the same as accepted.
        self.assertEqual(found['state'], 'submitted_unconfirmed')
        line = json.loads(listener.accept()[0].makefile().readline())
        self.assertEqual((line['session_id'], line['type'], line['message']),
                         (found['id'], 'user', {'role': 'user', 'content': 'Run the tests. Do not deploy.'}))
        self.assertEqual(self.windows()[0][-2:], ('run-claude', found['id']))

    def test_only_the_fixed_request_is_accepted(self):
        for fields in ({'agent': 'bash'}, {'group': '$(reboot)'}, {'name': 'a b'}, {'name': '-x'}, {'name': 'x' * 31}, {'name': 'a;b'},
                       {'message': 'a\nb'}, {'message': ''}, {'folder': '/etc'}, {'operation': '../started'}):
            with self.assertRaises(ValueError, msg=fields):
                self.ask(**fields)
        for action in ('kill', None):
            with self.assertRaises(KeyError):
                self.ask(action)
        self.assertFalse(self.commands)
        # Well formed, but there is no such group, or the name is taken.
        server = CodexServer(self.root / 'codex.sock')
        for n, fields in enumerate(({'group': 'studio'}, {'group': 'private'}, {'name': 'Spark'})):
            self.assertEqual(self.ask(operation=f'job_{n:064}', **fields), {'state': 'refused'}, fields)
        self.assertFalse(self.windows() + server.calls)
        self.assertEqual(self.ask()['state'], 'accepted')

    def test_the_relay_talks_to_it_in_lines(self):
        async def run():
            async def serve(reader, writer):
                self.assertEqual(json.loads(await reader.readline()), {'action': 'places'})
                writer.write(b'{"groups":[]}\n')
                writer.close()
            path = self.root / 'starter.sock'
            server = await asyncio.start_unix_server(serve, path)
            with patch.object(owner, 'STARTER', path):
                # It must belong to root, like the socket of the broker.
                with self.assertRaises(ValueError):
                    await owner.starter({'action': 'places'})
                with patch.object(owner, 'private'):
                    self.assertEqual(await owner.starter({'action': 'places'}), {'groups': []})
            server.close()
        asyncio.run(run())


if __name__ == '__main__':
    unittest.main()
