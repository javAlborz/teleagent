"""One-way status listener and separate authenticated session relay."""
import asyncio
from contextlib import contextmanager
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import ssl
import time

from inventory import check, encode, LIMIT, save, validate

STATE = Path('/state')
CURRENT = Path('/inventory/current')


@contextmanager
def locked(root):
    fd = os.open(root / 'lock', os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def invite(address, root=STATE, identity=None):
    token = secrets.token_hex(32)
    cert = ssl.PEM_cert_to_DER_cert(((identity or root) / 'server.crt').read_text())
    with locked(root):
        check(not (root / 'bound').exists())
        save(root / 'invite', encode({'expires': time.time() + 300, 'key': token}))
    return '.'.join([address.replace('.', '-'), hashlib.sha256(cert).hexdigest(), token])


def revoke(root=STATE, current=CURRENT):
    with locked(root):
        for name in ('invite', 'bound'):
            (root / name).unlink(missing_ok=True)
        current.unlink(missing_ok=True)


def proof(key, challenge, content):
    return hmac.digest(bytes.fromhex(key), b'teleagent/1\0' + challenge + encode(content),
                       'sha256').hex()


def accept(root, current, challenge, frame):
    check(set(frame) == {'proof', 'content'})
    data = frame['content']
    with locked(root):
        if set(data) == {'pair'}:
            check(not (root / 'bound').exists())
            invitation = json.loads((root / 'invite').read_bytes())
            check(time.time() < invitation['expires'])
            key = invitation['key']
            check(len(data['pair']) == 64 and len(bytes.fromhex(data['pair'])) == 32)
            check(hmac.compare_digest(frame['proof'], proof(key, challenge, data)))
            (root / 'invite').unlink()
            save(root / 'bound', data['pair'].encode())
        else:
            check(set(data) == {'rows'})
            key = (root / 'bound').read_text()
            check(hmac.compare_digest(frame['proof'], proof(key, challenge, data)))
            rows = validate(data['rows'])
            save(current, encode({'time': time.time(), 'rows': rows}), 0o644)


class Server:
    def __init__(self, root=STATE, current=CURRENT):
        self.root, self.current = root, current
        self.active = 0

    async def client(self, reader, writer):
        self.active += 1
        try:
            check(self.active <= 8)
            challenge = secrets.token_bytes(32)
            writer.write(challenge)
            raw = await asyncio.wait_for(reader.readline(), 4)
            check(0 < len(raw) <= LIMIT and raw.endswith(b'\n'))
            accept(self.root, self.current, challenge, json.loads(raw))
            writer.write(b'OK\n')
            await writer.drain()
        except (OSError, ValueError, UnicodeError, TypeError, KeyError, TimeoutError, RecursionError):
            pass
        finally:
            self.active -= 1
            writer.close()

    async def start(self, host, port):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_cert_chain(self.root / 'server.crt', self.root / 'server.key')
        return await asyncio.start_server(self.client, host, port, ssl=context, limit=LIMIT,
                                          ssl_handshake_timeout=4, backlog=16)


async def main():
    from media import Gate
    os.umask(0o077)
    CURRENT.unlink(missing_ok=True)
    gate = Gate(STATE, os.environ['MODE'])
    async with await Server().start('0.0.0.0', 9443) as server, \
            await asyncio.start_server(gate.client, '0.0.0.0', 9091, backlog=4) as media, \
            await gate.channel.listen(STATE) as relay:
        await asyncio.gather(server.serve_forever(), media.serve_forever(), relay.serve_forever(), gate.journal.keep())


if __name__ == '__main__':
    asyncio.run(main())
