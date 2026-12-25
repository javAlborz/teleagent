"""A separate authenticated outbound session channel. Never used by status peers."""
import asyncio
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import ssl

from inventory import check, encode
from owner import Owner, validate_request

PORT = 9445
MAX = 131072


async def write(writer, value):
    packet = encode(value)
    check(len(packet) <= MAX)
    writer.write(packet + b'\n')
    await writer.drain()


async def read(reader):
    raw = await reader.readline()
    check(0 < len(raw) <= MAX + 1 and raw.endswith(b'\n'))
    return json.loads(raw)


def mac(key, *parts):
    return hmac.digest(bytes.fromhex(key), b'teleagent/relay/1\0' + encode(parts), 'sha256').hex()


async def connect(peer, port=PORT):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    reader, writer = await asyncio.open_connection(peer['address'], port, ssl=ctx, limit=MAX + 1,
                                                    ssl_handshake_timeout=5)
    try:
        cert = writer.get_extra_info('ssl_object').getpeercert(binary_form=True)
        check(hmac.compare_digest(hashlib.sha256(cert).hexdigest(), peer['pin']))
        return reader, writer
    except BaseException:
        writer.close()
        raise


async def publish(peer, owner, port=PORT):
    async with asyncio.timeout(8):
        reader, writer = await connect(peer, port)
    key = peer['key']
    try:
        async with asyncio.timeout(6):
            nonce = await reader.readexactly(32)
            client = secrets.token_hex(32)
            await write(writer, {'nonce': client, 'auth': mac(key, 'agent', nonce.hex(), client)})
            response = await read(reader)
            check(hmac.compare_digest(response['auth'], mac(key, 'controller', nonce.hex(), client)))
        while True:
            frame = await asyncio.wait_for(read(reader), 23)
            if frame == {'ping': True}:
                await write(writer, {'pong': True})
                continue
            request = validate_request(frame)
            op = request['operation']

            async def authorize():
                nonce = secrets.token_hex(32)
                async with asyncio.timeout(2):
                    await write(writer, {'ready': op, 'nonce': nonce})
                    answer = await read(reader)
                    check(hmac.compare_digest(answer['commit'], mac(key, 'commit', nonce, request)))

            try:
                result = await owner.execute(request, authorize)
            except Exception:
                # The final native write may have happened. Never return local
                # exception strings, native identifiers or file names.
                result = {'state': 'outcome_unknown' if request['action'] == 'send' else 'unavailable'}
                if request['action'] == 'read':
                    # A successful history lookup with no message also returns unavailable.
                    result['read_failed'] = True
            await write(writer, {'operation': op, 'result': result})
    finally:
        writer.close()


async def run(credential):
    peer = json.loads(Path(credential).read_bytes())
    owner = Owner(peer['key'])
    while True:
        try:
            await publish(peer, owner)
        except Exception:
            await asyncio.sleep(4)


class Channel:
    """One peer, one in-flight request. Connection loss discards the request."""
    def __init__(self, state):
        self.state = state
        self.queue = asyncio.Queue(maxsize=1)
        self.writer = None
        self.busy = False
        self.pending = 0

    def current(self, key):
        return hmac.compare_digest((self.state / 'bound').read_text(), key)

    async def request(self, data, live):
        validate_request(data)
        check(self.writer is not None and not self.writer.is_closing() and not self.busy and live())
        self.busy = True
        result = asyncio.get_running_loop().create_future()
        try:
            self.queue.put_nowait((self.writer, data, live, result))
            return await asyncio.wait_for(result, 25)
        finally:
            result.cancel()
            self.busy = False

    async def exchange(self, reader, writer, key):
        try:
            pinned, data, live, result = await asyncio.wait_for(self.queue.get(), 8)
        except TimeoutError:
            check(self.current(key))
            await write(writer, {'ping': True})
            check(await asyncio.wait_for(read(reader), 4) == {'pong': True})
            return
        try:
            if result.done() or writer is not pinned or not live():
                return
            check(self.current(key))
            await write(writer, data)
            reply = await read(reader)
            if 'ready' in reply:
                check(data['action'] in ('read', 'send') and reply['ready'] == data['operation'])
                check(not result.done() and self.current(key) and live())
                await write(writer, {'commit': mac(key, 'commit', reply['nonce'], data)})
                reply = await read(reader)
            check(reply['operation'] == data['operation'])
            if not result.done() and live() and self.current(key):
                result.set_result(reply['result'])
        finally:
            if not result.done():
                result.set_exception(ConnectionError('session unavailable'))

    async def client(self, reader, writer):
        self.pending += 1
        try:
            check(self.pending <= 5)
            async with asyncio.timeout(5):
                challenge = secrets.token_bytes(32)
                writer.write(challenge)
                frame = await read(reader)
                if 'content' in frame:
                    from controller import accept
                    check(set(frame['content']) == {'pair'})
                    accept(self.state, None, challenge, frame)
                    writer.write(b'OK\n')
                    await writer.drain()
                    return
                key = (self.state / 'bound').read_text()
                client = frame['nonce']
                check(len(client) == 64 and
                      hmac.compare_digest(frame['auth'], mac(key, 'agent', challenge.hex(), client)))
                check(self.writer is None)
                self.writer = writer
                await write(writer, {'auth': mac(key, 'controller', challenge.hex(), client)})
            while True:
                await asyncio.wait_for(self.exchange(reader, writer, key), 30)
        except Exception:
            pass
        finally:
            if self.writer is writer:
                self.writer = None
            self.pending -= 1
            writer.close()

    async def listen(self, identity, host='0.0.0.0', port=PORT):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(identity / 'server.crt', identity / 'server.key')
        return await asyncio.start_server(self.client, host, port, ssl=ctx,
                                          limit=MAX + 1, ssl_handshake_timeout=4, backlog=8)


if __name__ == '__main__':
    import os
    check(os.geteuid() != 0)
    asyncio.run(run(Path(os.environ['CREDENTIALS_DIRECTORY']) / 'peer'))
