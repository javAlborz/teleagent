#!/usr/bin/env python3
"""Limited operator for a reviewed private cluster. Never streams a database."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parents[1]/'portable'))
import bridge
import device
from inventory import check

# Invoked as the controller account. No pairing secrets or database contents
# appear in kubectl arguments, output or logs.
CHECKPOINT = """import os, sqlite3, tempfile, pathlib
os.umask(0o077)
root = pathlib.Path('/state')
target = pathlib.Path(tempfile.mkdtemp(prefix='checkpoint-',dir=root))
with sqlite3.connect('file:/state/phone.db?mode=ro', uri=True, timeout=1) as source:
    with sqlite3.connect(target/'phone.db') as copy:
        source.backup(copy)
        with sqlite3.connect(':memory:') as restored:
            copy.backup(restored)
            if restored.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise RuntimeError('invalid checkpoint')
            if restored.execute('SELECT count(*) FROM phone').fetchone() != (1,):
                raise RuntimeError('missing ledger')
            restored.execute('SELECT count(*) FROM delivery').fetchone()
for path in [target/'phone.db',target,root]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    os.fsync(fd)
    os.close(fd)
print('Verified local ledger snapshot',target.name)
"""
INVITATION = """import sys
from pathlib import Path
sys.path.insert(0,'/opt')
from controller import invite, revoke
action, service, address=sys.argv[1:]
state=Path('/state')
root=state if service=='status' else state/'relay'
if action=='invite':
    print(invite(address, root, state))
else:
    revoke(root, Path('/inventory/current') if root==state else root/'current')
"""


def provision(folder):
    check(sys.stdout.isatty() and folder and folder.resolve()==folder)
    for path in [folder,folder/'hostname',folder/'password']:
        info=path.lstat()
        check(info.st_uid==os.geteuid() and not info.st_mode & 0o077)
        if path!=folder:
            check(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_size<=256)
    name=(folder/'hostname').read_text()
    password=(folder/'password').read_text()
    check(re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,245}\.ts\.net',name))
    check(re.fullmatch('[a-f0-9]{48}',password))
    host=subprocess.check_output(['tailscale','ip','-4'],text=True).strip()
    check(ipaddress.ip_address(host) in bridge.PRIVATE)
    device.add(host,password,phone_name=name)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--context',help='exact kubeconfig context')
    parser.add_argument('--namespace',default='teleagent')
    parser.add_argument('--device',type=Path,help='absolute path to the private device directory')
    parser.add_argument('action',choices=['doctor','checkpoint','invite','revoke','provision'])
    parser.add_argument('service',choices=['status','relay'],nargs='?')
    args=parser.parse_args()
    if args.action=='provision':
        return provision(args.device)
    check(args.context and re.fullmatch('[a-z][a-z0-9-]{0,60}[a-z0-9]',args.namespace))
    check(not args.namespace.startswith('kube-') and args.namespace!='default')
    base=['kubectl','--context='+args.context,'--namespace='+args.namespace]
    def get(kind,name):
        return json.loads(subprocess.check_output([*base,'get',kind,name,'-o','json']))
    pins=json.loads((HERE/'oci.json').read_bytes())
    for name,pin in pins.items():
        doc=get('deployment',name)
        wanted=doc['spec']
        status=doc['status']
        pod=wanted['template']['spec']
        container,=pod['containers']
        check(wanted['strategy']['type']=='Recreate' and wanted['replicas']==1)
        check(status.get('observedGeneration')==doc['metadata']['generation'])
        check(status.get('availableReplicas')==status.get('updatedReplicas')==status.get('replicas')==1)
        check(container['image']=='docker.io/library/teleagent-lab-'+name+'@sha256:'+pin)
        check(not pod['automountServiceAccountToken'] and container['imagePullPolicy']=='Never')
    for claim in ('teleagent-state','teleagent-inventory'):
        check(get('pvc',claim)['status']['phase']=='Bound')
    if args.action=='doctor':
        print('Three reviewed image references are ready. Both local volumes are bound.')
        return
    cmd=[*base,'exec','deployment/controller','-c','controller','--','python3','-I','-B','-c']
    if args.action=='checkpoint':
        subprocess.run([*cmd,CHECKPOINT],check=True,timeout=40)
        return
    check(args.service and sys.stdout.isatty())
    address=''
    if args.action=='invite':
        service=get('service',args.service)
        check(service['metadata']['annotations']['tailscale.com/expose']=='true')
        address=input('Verified private IP of the '+args.service+' proxy: ').strip()
        check(ipaddress.ip_address(address) in bridge.PRIVATE)
    subprocess.run([*cmd,INVITATION,args.action,args.service,address],check=True,timeout=15)


if __name__=='__main__':
    main()
