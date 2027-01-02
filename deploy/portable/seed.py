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
import re
import socket
import ssl
import stat
import subprocess
import sys
import uuid

SOURCE = Path(__file__).resolve().parents[2] / 'portable'
sys.path.insert(0, str(SOURCE))
from inventory import check, save
import bridge

operator = runpy.run_path(str(SOURCE / 'teleagent'))


def validated_identity(directory, name, address):
    # A Service proxy has a different identity than the operator's laptop.
    # Do not silently mint a certificate for the laptop.
    check(directory and name and re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,245}\.ts\.net',name))
    check({addr[4][0] for addr in socket.getaddrinfo(name,5061,socket.AF_INET)} == {address})
    check(directory.resolve() == directory and directory.stat().st_uid == os.geteuid()
          and not directory.stat().st_mode & 0o077)
    cert,key = directory/'sip.crt',directory/'sip.key'
    for path in (cert,key):
        info=path.lstat()
        check(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
              and info.st_nlink == 1 and not info.st_mode & 0o077 and 0 < info.st_size < 65536)
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert,key,password=lambda:'')
    subprocess.run(['openssl','verify','-purpose','sslserver','-verify_hostname',name,
                    '-untrusted',cert,cert],check=True,stdout=subprocess.DEVNULL)
    return cert.read_bytes(),key.read_bytes()


def initialize(directory, address, lab, identity=None, name=None):
    ip = ipaddress.IPv4Address(address)
    if lab:
        check(ip in ipaddress.ip_network('10.43.0.0/16') and not identity and not name)
        key = ''
    else:
        check(ip in bridge.PRIVATE and sys.stdin.isatty())
        certificate, private_key = validated_identity(identity,name,address)
        key = getpass.getpass('Realtime API key: ').strip()
        check(16 <= len(key) <= 512 and key.isascii() and all(32 < ord(c) < 127 for c in key))
    directory.mkdir(mode=0o700)
    for role in ('pbx','voice','controller','device'):
        (directory/role).mkdir(mode=0o700)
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
        save(pbx/'sip.crt', certificate)
        save(pbx/'sip.key', private_key)
        save(directory/'device/hostname', name.encode())
    doors = {leg: str(uuid.uuid4()) for leg in ('7','77','9')}
    lines = '[handset]\n'
    for leg, secret in doors.items():
        lines += (f'exten => {leg},1,Answer()\n'
                  ' same => n,Set(TIMEOUT(absolute)=1800)\n'
                  f' same => n,Dial(AudioSocket/controller:9091/{secret}/c(slin24),10)\n'
                  ' same => n,Hangup()\n')
    save(owner/'doors',json.dumps(doors).encode())
    save(pbx/'lines.conf',lines.encode())


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path)
    parser.add_argument('address')
    parser.add_argument('--lab',action='store_true')
    parser.add_argument('--identity',type=Path,help='private directory with the phone proxy TLS chain and key')
    parser.add_argument('--name',help='DNS name of the PBX service on the tailnet')
    args = parser.parse_args()
    initialize(args.directory,args.address,args.lab,args.identity,args.name)
