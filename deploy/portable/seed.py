#!/usr/bin/env python3
"""Create separate application identities in a new private directory."""
import argparse
import getpass
import ipaddress
import json
import os
from pathlib import Path
import runpy
import secrets
import subprocess
import sys
import uuid

SOURCE = Path(__file__).resolve().parents[2] / 'portable'
sys.path.insert(0, str(SOURCE))
from inventory import check, save
import bridge
import device

operator = runpy.run_path(str(SOURCE / 'teleagent'))


def initialize(directory, address, lab):
    ip = ipaddress.IPv4Address(address)
    if lab:
        check(ip in ipaddress.ip_network('10.43.0.0/16'))
        key = ''
    else:
        check(ip in bridge.PRIVATE and sys.stdin.isatty())
        key = getpass.getpass('Realtime API key: ').strip()
        check(16 <= len(key) <= 512 and key.isascii() and all(32 < ord(c) < 127 for c in key))
    directory.mkdir(mode=0o700)
    for name in ('pbx','voice','controller','device'):
        (directory/name).mkdir(mode=0o700)
    pbx = directory/'pbx'
    owner = directory/'controller'
    password = secrets.token_hex(24)
    save(directory/'device/password', password.encode())
    save(pbx/'pjsip.conf', operator['sip'](address,password).encode())
    save(directory/'voice/provider', key.encode())
    operator['certificate'](owner)
    if lab:
        subprocess.run(['openssl','req','-new','-newkey','ec','-pkeyopt','ec_paramgen_curve:prime256v1',
                        '-x509','-nodes','-days','1','-subj','/CN=lab','-addext','subjectAltName=IP:'+address,
                        '-keyout',pbx/'sip.key','-out',pbx/'sip.crt'], check=True, stderr=subprocess.DEVNULL)
    else:
        device.tls_identity(address, pbx/'sip.crt', pbx/'sip.key')
    doors = {leg: str(uuid.uuid4()) for leg in ('7','77','9')}
    lines = '[handset]\n'
    for leg, secret in doors.items():
        lines += (f'exten => {leg},1,Answer()\n'
                  ' same => n,Set(TIMEOUT(absolute)=600)\n'
                  f' same => n,AudioSocket({secret},controller:9091)\n'
                  ' same => n,Hangup()\n')
    save(owner/'doors',json.dumps(doors).encode())
    save(pbx/'lines.conf',lines.encode())


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path)
    parser.add_argument('address')
    parser.add_argument('--lab',action='store_true')
    args = parser.parse_args()
    initialize(args.directory,args.address,args.lab)
