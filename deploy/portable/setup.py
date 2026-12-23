#!/usr/bin/env python3
"""Installer for disposable, private Teleagent environments. No live imports."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
PHONE = PROJECT/'portable'
BUNDLE = 'ed9c776f42d5b874739bd04f8a45626b8c31af8c60cbf3a50e25a95473066afb'
STATE = Path('/var/lib/teleagent-portable-lab')
STATUS = ['teleagent','controller.py','bridge.py','inventory.py','discover.py','device.py']
RELAY = ['relay.py','owner.py','inventory.py','teleagent-session-relay.service']


def require(condition, reason):
    if not condition:
        raise SystemExit(reason)


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def check_image(role, image, config, manifest):
    # Docker's classic store identifies images by configuration. The containerd
    # store uses the selected OCI target instead. Never accept a tag, a prefix
    # or the other role's digest, even when the underlying layers are shared.
    descriptor = image.get('Descriptor')
    expected = 'sha256:' + config
    if descriptor is not None:
        expected = 'sha256:' + manifest
        require(isinstance(descriptor, dict) and
                descriptor.get('mediaType') == 'application/vnd.oci.image.manifest.v1+json' and
                descriptor.get('digest') == expected, f'{role} manifest mismatch.')
    require(image.get('Id') == expected and image.get('Os') == 'linux' and
            image.get('Architecture') == 'amd64', f'{role} container identity mismatch.')


def load_bundle(path):
    # Keep one open file for the check and the input to Docker. Never unpack
    # guest packages on the operator's machine.
    with path.open('rb') as raw:
        require(hashlib.file_digest(raw, 'sha256').hexdigest() == BUNDLE,
                'Unexpected archive. Use the reviewed lab build for this revision.')
        raw.seek(0)
        with tarfile.open(fileobj=raw, mode='r:') as archive:
            image = archive.getmember('images.tar')
            require(image.isfile() and image.size < 1024**3, 'Unexpected image member')
            # Do not unpack paths or copy the uncompressed image to a host file.
            with archive.extractfile(image) as stream, subprocess.Popen(
                    ['docker','load'],stdin=subprocess.PIPE) as process:
                with process.stdin:
                    shutil.copyfileobj(stream, process.stdin, length=1024**2)
                require(process.wait()==0,'Docker rejected the archive.')


def check_images():
    configs = json.loads((HERE/'images.json').read_bytes())
    manifests = json.loads((HERE/'oci.json').read_bytes())
    require(set(configs) == set(manifests) == {'pbx','voice','controller'}, 'Unexpected image roles.')
    for role, expected in configs.items():
        image, = json.loads(output('docker','image','inspect','teleagent-lab-'+role+':1'))
        check_image(role, image, expected, manifests[role])


def phone(args):
    require(os.getuid()==0,'Use sudo for --phone on a dedicated Linux machine.')
    require(not STATE.exists() and not STATE.is_symlink() and not Path('/opt/teleagent/current').exists(),
            'An installation already exists. This command only initializes an empty server.')
    require(args.lab != args.private_test, 'Choose --lab or --private-test.')
    require(args.bundle, 'Supply a matching lab.tar with --bundle.')
    run('docker','compose','version')
    require(not output('docker','ps','-aq','--filter','label=com.docker.compose.project=teleagent-portable-lab'),
            'Existing phone containers found.')
    if args.private_test:
        require(sys.stdin.isatty() and sys.stdout.isatty() and shutil.which('qrencode'),
                'Private setup needs a terminal and qrencode.')
        run('tailscale','ip','-4',stdout=subprocess.DEVNULL)
    load_bundle(args.bundle)
    check_images()
    cli = ['/usr/bin/python3','-I','-B',HERE/'operator.py']
    run(*cli,'install',*(['--lab'] if args.lab else []))
    run(*cli,'doctor')
    if args.lab:
        print('Ready for synthetic tests on loopback. No provider or handset was configured.')
    else:
        print('Use a new disposable handset profile. Pair the agent host separately.')
        if input('Provision a fresh Linphone profile now? [y/N] ').strip().lower() == 'y':
            run(*cli,'device','add')


def bridge(args):
    require(os.getuid()!=0,'Run --agent as the local agent owner.')
    require(args.workspace or args.home_session,'Choose at least one --workspace or --home-session.')
    require(shutil.which('systemctl'), 'User systemd is required.')
    destination = Path.home()/'.local/share/teleagent-status'
    destination.mkdir(parents=True, mode=0o700, exist_ok=True)
    require(destination.resolve()==destination and destination.stat().st_uid==os.getuid()
            and not destination.stat().st_mode & 0o077 and re.fullmatch(r'/[a-zA-Z0-9_./-]+',str(destination)),
            'Unsafe installation directory.')
    stage = Path(tempfile.mkdtemp(prefix='version-', dir=destination))
    for name in STATUS:
        shutil.copyfile(PHONE/name,stage/name)
    cli = ['/usr/bin/python3','-B',stage/'teleagent','bridge']
    opts = [part for w in args.workspace for part in ('--workspace',w)]
    opts += [part for w in args.exclude for part in ('--exclude',w)]
    if args.home_session:
        opts.append('--home-session')
    if args.tmux:
        opts.append('--tmux')
    run(*cli,'install',*opts)
    print('Installed status client at',stage)
    if args.pair:
        run(*cli,'pair')
    else:
        print('To pair, run',*cli,'pair')


def broker(target):
    require(os.getuid()!=0, 'Build the broker package as an unprivileged user.')
    require(int(output('node','-p','process.versions.node.split(".")[0]'))==24, 'Use Node 24.')
    require(not target.exists() and not target.is_symlink(), 'Choose a new package directory.')
    # Limit source files to the broker module graph. Never include a developer
    # environment, a local configuration, agent sessions or a dependency cache.
    target.mkdir(mode=0o700)
    app = target/'claude-api-server'
    todo = [PROJECT/'claude-api-server/owner-session-broker-service.js']
    seen = set()
    while todo:
        path = todo.pop().resolve(strict=True)
        if path in seen:
            continue
        seen.add(path)
        rel = path.relative_to(PROJECT)
        require(rel.parts[0] in ('lib','claude-api-server') and rel.suffix=='.js',
                'Unexpected dependency in owner broker.')
        (target/rel.parent).mkdir(exist_ok=True,parents=True)
        shutil.copyfile(path,target/rel)
        for name in re.findall(r"""require\(['"](\.[^'"]+)['"]\)""",path.read_text()):
            todo.append(path.parent/(name if name.endswith('.js') else name+'.js'))
    for name in ['package.json','package-lock.json']:
        shutil.copyfile(PROJECT/'claude-api-server'/name,app/name)
    # This separate package is scoped to the real owner on its build host.
    # Retain the same admission checks for the owner's bounded systemd slice
    # and the broker's own storage, regardless of the host's mount layout.
    admission = app/'owner-session-admission.js'
    profile = admission.read_text()
    require(profile.count('user-1000') == 2 and profile.count("'/srv/hermes-state'") == 1,
            'Unreviewed admission profile. Stop before staging.')
    admission.write_text(profile.replace('user-1000','user-'+str(os.getuid())).replace(
        "'/srv/hermes-state'", "'/var/lib/teleagent-owner-session'"))
    run('npm','ci','--omit=dev','--no-fund','--no-audit',cwd=app)
    run('node','-e',"require('./owner-session-broker-service'); require('better-sqlite3')(':memory:').close()",cwd=app)
    relay = target/'relay'
    relay.mkdir()
    for name in RELAY:
        shutil.copyfile(PHONE/name,relay/name)
    shutil.copyfile(PROJECT/'deploy/owner-plane/teleagent-owner-session.socket',target/'teleagent-owner-session.socket')
    shutil.copyfile(HERE/'BROKER.md',target/'BROKER.md')
    (target/'teleagent-owner-session.service').write_text(
        (HERE/'broker.service').read_text().replace('@OWNER_UID@',str(os.getuid())))
    (target/'teleagent-owner-session.conf').write_text(
        'd /run/teleagent-owner-session 0711 root root -\n')
    print('Broker and relay staged with no active service or credentials. Read',target/'BROKER.md')


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__,prog='./install.sh')
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--phone',action='store_true',help='install on a new Docker host')
    mode.add_argument('--agent',action='store_true',help='set up a read-only status bridge')
    mode.add_argument('--broker',type=Path,metavar='NEW_DIRECTORY',help='build a disabled native broker and relay package')
    parser.add_argument('--bundle',type=Path)
    for flag in ('lab','private-test','home-session','tmux','pair'):
        parser.add_argument('--'+flag,action='store_true')
    for flag in ('workspace','exclude'):
        parser.add_argument('--'+flag,action='append',default=[])
    args=parser.parse_args()
    require(sys.platform=='linux' and sys.version_info>=(3,11),'Use Linux with Python 3.11 or later.')
    require(args.phone or not (args.bundle or args.lab or args.private_test), 'Phone options require --phone.')
    require(args.agent or not (args.workspace or args.exclude or args.home_session or args.tmux or args.pair),
            'Agent options require --agent.')
    if args.phone:
        phone(args)
    elif args.agent:
        bridge(args)
    else:
        broker(args.broker)


if __name__ == '__main__':
    main()
