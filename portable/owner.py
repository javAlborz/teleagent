"""Dedicated relay process. Its local peers are the enrolled-session broker and, for new sessions, the starter."""
import asyncio
import hmac
import json
from pathlib import Path
import re
import stat
import unicodedata

from inventory import check, encode

SOCKET = Path('/run/teleagent-owner-session/broker.sock')
STARTER = Path('/run/teleagent-session-starter/starter.sock')
ROUTES = {'context', 'health', 'windows', 'inspect', 'prepare', 'forward', 'result', 'panic'}
LABEL = re.compile('[a-zA-Z0-9][a-zA-Z0-9 ._-]{0,79}')
# A new session gets a name that is easy to say and safe in a window title.
NAME = re.compile('[a-zA-Z0-9](?:-?[a-zA-Z0-9]){0,29}')
HEX = re.compile('[a-f0-9]{64}')
OPERATION = re.compile('job_[a-f0-9]{64}')


def plain(message):
    check(isinstance(message, str) and message == message.strip() and
          1 <= len(message) <= 4000 and len(message.encode()) <= 12000)
    check(all(unicodedata.category(c) not in ('Cc', 'Cf', 'Zl', 'Zp', 'Cs') for c in message))
    return message


async def broker(route, body=None):
    """Fixed local API, no proxy environment, arbitrary path or redirect."""
    check(route in ROUTES and (body is None) == (route in ('health', 'context', 'windows')))
    private(SOCKET)
    return await _exchange(SOCKET, route, body)


def private(path):
    directory, socket = path.parent.lstat(), path.lstat()
    check(path.resolve(strict=True) == path and directory.st_uid == 0
          and not directory.st_mode & 0o022 and socket.st_uid == 0
          and stat.S_ISSOCK(socket.st_mode) and not socket.st_mode & 0o007)


async def starter(request):
    """Ask the program that starts sessions. It takes one line and answers with one line."""
    private(STARTER)
    async with asyncio.timeout(14):
        reader, writer = await asyncio.open_unix_connection(STARTER, limit=65536)
        try:
            writer.write(encode(request) + b'\n')
            await writer.drain()
            return json.loads(await reader.readuntil(b'\n'))
        finally:
            writer.close()


async def _exchange(path, route, body):
    method = 'GET' if body is None else 'POST'
    data = b'' if body is None else encode(body)
    check(len(data) <= 32768)
    async with asyncio.timeout(12):
        reader, writer = await asyncio.open_unix_connection(path, limit=65536)
        try:
            head = (f'{method} /v1/{route} HTTP/1.1\r\nHost: localhost\r\n'
                    f'Connection: close\r\nContent-Type: application/json\r\n'
                    f'Content-Length: {len(data)}\r\n\r\n')
            writer.write(head.encode() + data)
            await writer.drain()
            header = await reader.readuntil(b'\r\n\r\n')
            check(header.startswith(b'HTTP/1.1 200 ') and len(header) <= 8192)
            lengths = re.findall(rb'\r\ncontent-length: ([0-9]+)\r\n', header.lower())
            check(len(lengths) == 1 and int(lengths[0]) <= 65536)
            obj = json.loads(await reader.readexactly(int(lengths[0])))
            check(obj['success'] is True)
            return obj['result']
        finally:
            writer.close()


def validate_request(data):
    check(type(data) is dict)
    action = data['action']
    fields = {'list': set(), 'windows': set(), 'panic': set(), 'places': set(), 'select': {'target'},
              'read': {'target', 'index'}, 'send': {'target', 'message'},
              'start': {'agent', 'group', 'name', 'message'}}[action]
    check(set(data) == fields | {'action', 'operation'})
    check(OPERATION.fullmatch(data['operation']))
    if 'target' in data:
        check(HEX.fullmatch(data['target']))
    if action == 'read':
        check(type(data['index']) is int and 1 <= data['index'] <= 6)
    if action == 'start':
        check(data['agent'] in ('codex', 'claude') and LABEL.fullmatch(data['group']) and NAME.fullmatch(data['name']))
    if action in ('send', 'start'):
        plain(data['message'])
    return data


class Owner:
    """Prepare against one catalog identity. Only release the exact prepared plan."""
    def __init__(self, key, rpc=broker, starter=starter):
        self.rpc, self.starter = rpc, starter
        self.key = bytes.fromhex(key)

    def ref(self, session, provider, label):
        # A label change must not silently retarget a spoken instruction.
        return hmac.digest(self.key, b'owner-target/1\0' + encode([session, provider, label]), 'sha256').hex()

    async def inventory(self):
        view = await self.rpc('context')
        groups = {g['id']: g['name'] for g in view['groups'] if LABEL.fullmatch(g['name'])}
        rows = {}
        for s in view['sessions']:
            check(s['provider'] in ('codex', 'claude') and LABEL.fullmatch(s['label']))
            ref = self.ref(s['id'], s['provider'], s['label'])
            check(ref not in rows)
            rows[ref] = (s['id'], dict(target=ref, provider=s['provider'], label=s['label'],
                                      groups=[groups[g] for g in s['groupIds'] if g in groups][:8]))
        check(len(rows) <= 128)
        return rows

    async def execute(self, data, authorize):
        """What fails before the broker is asked to deliver, or the starter to start, is refused, not uncertain."""
        self.asked = False
        try:
            return await self.perform(data, authorize)
        except Exception:
            if data['action'] in ('send', 'start') and not self.asked:
                return {'state': 'refused'}
            raise

    async def perform(self, data, authorize):
        data = validate_request(data)
        action, op = data['action'], data['operation']
        if action == 'panic':
            result = await self.rpc('panic', {})
            return {'state': 'locked' if result.get('locked') is True else 'partial',
                    'deliveryQuiesced': result.get('deliveryQuiesced') is True}
        health = await self.rpc('health')
        check(health['ready'] is True and health['deliveryPolicy'] == 'native-session-permissions-v1')
        if action == 'places':
            found = await self.starter({'action': 'places'})
            return {kind: [n for n in found[kind] if LABEL.fullmatch(n)][:most] for kind, most in (('groups', 64), ('names', 256))}
        if action == 'start':
            # Fresh live-call check. The starter records the operation before it opens anything.
            await authorize()
            self.asked = True
            try:
                receipt = await self.starter(data)
            except (OSError, ValueError, TimeoutError, asyncio.IncompleteReadError):
                # A lost response can only be reconciled by a read. Never start twice.
                receipt = await self.starter({'action': 'result', 'operation': op})
            state = receipt['state']
            check(state in ('accepted', 'submitted_unconfirmed', 'refused', 'outcome_unknown'))
            if state in ('refused', 'outcome_unknown'):
                return {'state': state}
            # The catalog will show it under this reference once the host has found it.
            return {'state': state, 'target': self.ref(receipt['id'], data['agent'], data['name'])}
        if action == 'windows':
            windows = (await self.rpc('windows'))['windows']
            rows = []
            for w in windows:
                groups = [g for g in w['groups'] if LABEL.fullmatch(g)]
                label = w.get('name') or 'unnamed'
                if not LABEL.fullmatch(label):
                    continue
                for pane in w['panes']:
                    check(pane['agent'] in ('codex', 'claude', 'pi'))
                    flags = pane['flags']
                    if flags is None:
                        states = ['unknown']
                    else:
                        states = [k for k in ('waiting', 'working', 'unread') if flags.get(k) is True]
                    rows.append(dict(label=label, groups=groups[:8], agent=pane['agent'],
                                     states=states or ['idle']))
            return {'windows': rows}
        catalog = await self.inventory()
        if action == 'list':
            return {'sessions': [row for _, row in catalog.values()]}
        local_id, row = catalog[data['target']]
        inspected = await self.rpc('inspect', dict(id=local_id, history=False))
        check(inspected['id'] == local_id and inspected['label'] == row['label'] and
              inspected['provider'] == row['provider'] and HEX.fullmatch(inspected['sessionFingerprint']))
        if action == 'select':
            return {'state': 'selected', 'label': row['label']}
        if action == 'read':
            await authorize()
            result = await self.rpc('inspect', dict(id=local_id, history=True,
                                    selection=dict(anchor='end', role='assistant', index=data['index'])))
            check(result['id'] == local_id and result['label'] == row['label']
                  and result['sessionFingerprint'] == inspected['sessionFingerprint'])
            selected = result['history']['selectedMessage']
            if selected is None:
                return {'state': 'unavailable'}
            check(selected['role'] == 'assistant' and len(selected['text']) <= 2000)
            return {'state': 'reply', 'text': selected['text'], 'clipped': bool(selected['clipped'])}

        prepared = await self.rpc('prepare', dict(id=local_id, operationId=op, message=data['message']))
        request = prepared['request']
        check(prepared['id'] == local_id and prepared['label'] == row['label'] and
              request['operationId'] == op and request['message'] == data['message'] and
              request['provider'] == row['provider'] and
              request['sessionFingerprint'] == inspected['sessionFingerprint'] and
              request['expectedTurnId'] == inspected['activeTurnId'] and HEX.fullmatch(prepared['planHash']))
        # Fresh live-call check after all potentially blocking native inspections.
        # The broker rechecks enrollment, endpoint, turn, lock and host admission
        # and commits the intent before the one native write.
        await authorize()
        self.asked, denied = True, False
        try:
            receipt = await self.rpc('forward', dict(id=local_id, request=request))
        except (OSError, ValueError, TimeoutError, asyncio.IncompleteReadError) as error:
            # A lost response can only be reconciled by a read. Never resubmit.
            denied = isinstance(error, ValueError)
            receipt = await self.rpc('result', dict(operationId=op, planHash=prepared['planHash']))
        if denied and receipt is None:
            # The broker answered with an error and has no record. It records a message before it delivers it.
            return {'state': 'refused'}
        if not receipt or receipt.get('operationId') != op or receipt.get('completed') is not False:
            return {'state': 'outcome_unknown'}
        check(receipt['state'] in ('accepted', 'submitted_unconfirmed', 'outcome_unknown'))
        return {'state': receipt['state']}
