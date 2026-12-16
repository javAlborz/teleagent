"""User service. Only outbound authenticated status uploads are implemented."""
import asyncio
import getpass
import hashlib
import hmac
from ipaddress import ip_address, ip_network
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import sys

from controller import proof
from discover import discover
from inventory import check, encode, save, validate

BASE = Path.home() / '.local/state/teleagent-status'
SERVICE = 'teleagent-status.service'
PRIVATE = ip_network('100.64.0.0/10')


def endpoint(invitation):
    address, pin, token = invitation.strip().split('.')
    address = str(ip_address(address.replace('-', '.')))
    check(address == '127.0.0.1' or ip_address(address) in PRIVATE)
    check(re.fullmatch('[a-f0-9]{64}', pin) and re.fullmatch('[a-f0-9]{64}', token))
    return dict(address=address, pin=pin, key=token)


async def exchange(config, data, port=9443):
    # The out-of-band invitation supplies the exact DER fingerprint. Nothing
    # secret is written until after the peer check.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    async with asyncio.timeout(7):
        reader, writer = await asyncio.open_connection(config['address'], port, ssl=ctx, limit=128)
        try:
            cert = writer.get_extra_info('ssl_object').getpeercert(binary_form=True)
            check(hmac.compare_digest(hashlib.sha256(cert).hexdigest(), config['pin']))
            challenge = await reader.readexactly(32)
            digest = proof(config['key'], challenge, data)
            writer.write(encode({'content': data, 'proof': digest}) + b'\n')
            await writer.drain()
            check(await reader.readexactly(3) == b'OK\n')
        finally:
            writer.close()


async def run():
    config = json.loads((BASE / 'config').read_bytes())
    peer = json.loads((BASE / 'peer').read_bytes())
    while True:
        try:
            rows = await asyncio.wait_for(discover(config, peer['key']), 10)
            await exchange(peer, {'rows': validate(rows)})
        except Exception:
            print('Status refresh failed. Check native agents and pairing.', file=sys.stderr)
        await asyncio.sleep(10)


def install(args):
    workspace = [Path(p).resolve(strict=True) for p in args.workspace]
    home = Path.home().resolve()
    check(all(p.is_dir() and p.is_relative_to(home) and p != home for p in workspace))
    if args.home_session:
        workspace.append(home)
    check(workspace)
    private = ['.ssh', '.gnupg', '.config', '.codex', '.claude', '.local', '.kube', '.secrets']
    excluded = [str((home / path).resolve()) for path in private + args.exclude]
    save(BASE / 'config', encode(dict(workspaces=[str(p) for p in workspace],
                                         exclude=excluded, tmux=args.tmux)))
    unit = home / '.config/systemd/user' / SERVICE
    unit.parent.mkdir(parents=True, exist_ok=True)
    source = str(Path(__file__).resolve().with_name('teleagent'))
    check(re.fullmatch(r'/[a-zA-Z0-9_./-]+', source))
    save(unit, f"""[Unit]
Description=Teleagent status publisher
[Service]
ExecStart=/usr/bin/python3 -B {source} bridge run
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=read-only
RestrictAddressFamilies=AF_UNIX AF_INET
Restart=on-failure
RestartSec=10
UMask=0077
[Install]
WantedBy=default.target
""".encode())
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
    if (BASE / 'peer').exists():
        subprocess.run(['systemctl', '--user', 'restart', SERVICE], check=True)


def command(args):
    check(os.getuid() != 0)
    BASE.mkdir(parents=True, mode=0o700, exist_ok=True)
    check(not BASE.is_symlink() and BASE.stat().st_uid == os.getuid()
          and not BASE.stat().st_mode & 0o077)
    if args.action == 'install':
        return install(args)
    if args.action == 'run':
        return asyncio.run(run())
    if args.action == 'pair':
        check((BASE / 'config').is_file() and sys.stdin.isatty())
        peer = endpoint(getpass.getpass('One-time invitation: '))
        key = secrets.token_hex(32)
        asyncio.run(exchange(peer, {'pair': key}))
        save(BASE / 'peer', encode({**peer, 'key': key}))
        subprocess.run(['systemctl', '--user', 'enable', SERVICE], check=True)
        subprocess.run(['systemctl', '--user', 'restart', SERVICE], check=True)
