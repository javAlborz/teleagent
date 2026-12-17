"""Synthetic handset and status bridge for a disposable guest or CI cluster."""
import asyncio
import base64
import hashlib
import json
from pathlib import Path
import re
import secrets
import socket
import ssl
import struct
import time

import bridge
import controller
from inventory import check, snapshot

ROOT = Path('/var/lib/teleagent-portable-lab')
HOST = '127.0.0.1'
ROW = dict(source='native', provider='codex', id='abcde1234567', state='waiting', unread=False)


def md5(text):
    return hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()


def auth(challenge, uri):
    fields = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
    realm, nonce = fields['realm'], fields['nonce']
    cnonce = secrets.token_hex(8)
    password = (ROOT / 'password').read_text()
    a1, a2 = md5(f'1001:{realm}:{password}'), md5('INVITE:' + uri)
    digest = md5(f'{a1}:{nonce}:00000001:{cnonce}:auth:{a2}')
    value = (f'Digest username="1001", realm="{realm}", nonce="{nonce}", uri="{uri}", '
             f'response="{digest}", algorithm=MD5, qop=auth, nc=00000001, cnonce="{cnonce}"')
    if 'opaque' in fields:
        value += ', opaque="' + fields['opaque'] + '"'
    return value


def handset(extension='7', *, routed=False):
    from pylibsrtp import Policy, Session
    check(extension in ('7', '77'))
    destination = f'sip:{extension}@{HOST}'
    ctx = ssl.create_default_context(cafile=str(ROOT / 'private/sip.crt'))
    with ctx.wrap_socket(socket.create_connection((HOST, 5061), timeout=5), server_hostname=HOST) as sip, \
            sip.makefile('rb') as stream, \
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as rtp:
        print('Handset negotiated', sip.version())
        key = secrets.token_bytes(30)
        sender = Session(policy=Policy(key=key, ssrc_type=Policy.SSRC_ANY_OUTBOUND))
        sip.settimeout(4)
        local = sip.getsockname()[0] if routed else HOST
        rtp.bind((local, 0))
        rtp.setblocking(False)
        source = f'{local}:{sip.getsockname()[1]}'
        call_id = secrets.token_hex(16)
        tag = secrets.token_hex(6)
        dest = '<' + destination + '>'
        sdp = (f'v=0\r\no=phone 1 1 IN IP4 {local}\r\ns=lab\r\nc=IN IP4 {local}\r\n'
               f't=0 0\r\nm=audio {rtp.getsockname()[1]} RTP/SAVP 0\r\na=rtpmap:0 PCMU/8000\r\n'
               f'a=crypto:1 AES_CM_128_HMAC_SHA1_80 inline:{base64.b64encode(key).decode()}\r\n'
               'a=ptime:20\r\na=sendrecv\r\n')

        def send(method, seq, branch, to=dest, digest='', uri=destination):
            body = sdp if method == 'INVITE' else ''
            lines = [f'{method} {uri} SIP/2.0',
                     f'Via: SIP/2.0/TLS {source};branch=z9hG4bK{branch};rport;alias',
                     'Max-Forwards: 10', f'From: <sip:1001@{HOST}>;tag={tag}',
                     'To: ' + to, 'Call-ID: ' + call_id, f'CSeq: {seq} {method}',
                     f'Contact: <sip:1001@{source};transport=tls>']
            if body:
                lines.append('Content-Type: application/sdp')
            if digest:
                lines.append('Authorization: ' + digest)
            lines += [f'Content-Length: {len(body)}', '', body]
            sip.sendall('\r\n'.join(lines).encode())

        def expect(code, seq):
            for _ in range(16):
                lines = []
                while True:
                    line = stream.readline(4096)
                    check(line and len(lines) < 80)
                    if line == b'\r\n':
                        break
                    lines.append(line.decode().strip())
                if not lines[0].startswith('SIP/2.0 '):
                    raise ValueError('PBX ended the call before the echo test completed')
                status = int(lines[0].split()[1])
                headers = {k.lower(): v.strip() for k, v in (s.split(':', 1) for s in lines[1:])}
                size = int(headers.get('content-length', 0))
                check(0 <= size <= 8192)
                body = stream.read(size).decode()
                if status < 200 or headers.get('cseq', '').split()[0] != str(seq):
                    continue
                print('SIP', status, flush=True)
                check(status == code and headers['call-id'] == call_id)
                return headers, body
            raise ValueError('no final response')

        send('INVITE', 1, tag + 'a')
        denied, _ = expect(401, 1)
        send('ACK', 1, tag + 'a', denied['to'])
        send('INVITE', 2, tag + 'b', digest=auth(denied['www-authenticate'], destination))
        ok, body = expect(200, 2)
        contact = re.search('<([^>]+)>', ok['contact'])[1]
        send('ACK', 2, tag + 'c', ok['to'], uri=contact)
        media = int(re.search(r'm=audio (\d+)', body)[1])
        if routed:
            check(f'c=IN IP4 {HOST}' in body.splitlines())
        check(18000 <= media <= 18009)
        check('RTP/SAVP' in body)
        answer = re.search(r'a=crypto:1 AES_CM_128_HMAC_SHA1_80 inline:([A-Za-z0-9+/=]+)', body)
        check(answer)
        receiver = Session(policy=Policy(key=base64.b64decode(answer[1], validate=True),
                                         ssrc_type=Policy.SSRC_ANY_INBOUND))
        # Asterisk decodes G.711 and encodes the reflected PCM. Avoid silence
        # and quantization boundary values. Check the payload, not just packets.
        tone = bytes([0x90, 0xa0, 0xb0, 0xc0, 0x10, 0x20, 0x30, 0x40]) * 20
        received = 0
        for seq in range(80):
            packet = struct.pack('!BBHII', 128, 0, seq, seq * 160, 12345) + tone
            rtp.sendto(sender.protect(packet), (HOST, media))
            time.sleep(.020)
            try:
                reply, addr = rtp.recvfrom(2048, socket.MSG_DONTWAIT)
                if addr[0] == HOST and receiver.unprotect(reply)[-160:] == tone:
                    received += 1
            except (TimeoutError, BlockingIOError):
                pass
        send('BYE', 3, tag + 'd', ok['to'], uri=contact)
        expect(200, 3)
        print('Matching SRTP echo frames', received, 'on', extension, flush=True)
        check(received >= 20)


async def inventory():
    root, current = ROOT / 'state', ROOT / 'inventory/current'
    import os
    peer = bridge.endpoint(controller.invite(HOST, root))
    os.chown(root / 'invite', 20103, 20103)
    check((root / 'lock').stat().st_uid == 20103)
    key = secrets.token_hex(32)
    await bridge.exchange(peer, {'pair': key})
    await bridge.exchange({**peer, 'key': key}, {'rows': [ROW]})
    check(snapshot(current) == [ROW])
    controller.revoke(root, current)
    check(not current.exists())
    print('PASS synthetic bridge', flush=True)


if __name__ == '__main__':
    check(json.loads((ROOT / 'host').read_bytes()) ==
          {'ADDRESS': HOST, 'MODE': 'echo', 'schema': 2})
    asyncio.run(inventory())
    handset()
