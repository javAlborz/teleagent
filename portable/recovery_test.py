"""Destructive test only inside a fresh, disposable loopback installation."""
import asyncio
import json
from pathlib import Path
import runpy
import subprocess
import tempfile

from inventory import check
from smoke import HOST, ROOT, inventory, handset


def run():
    cli = Path(__file__).with_name('teleagent')
    app = runpy.run_path(str(cli))
    check(json.loads((ROOT / 'host').read_bytes()) ==
          {'ADDRESS': HOST, 'MODE': 'echo', 'schema': 2})
    prior = (ROOT / 'state/server.crt').read_bytes()
    password = (ROOT / 'password').read_bytes()
    subprocess.run([cli, 'rotate', 'device'], check=True)
    check((ROOT / 'password').read_bytes() != password)
    password = (ROOT / 'password').read_bytes()
    handset('77')
    backup = Path(subprocess.check_output([cli, 'backup'], text=True).strip())
    check(backup.parent == ROOT and not (backup / 'state').exists())
    check((backup / 'phone.db').stat().st_size > 0)
    app['compose'](app['release_state']()['current'], 'down')
    saved = Path(tempfile.mkdtemp(dir=ROOT.parent)) / 'original'
    ROOT.rename(saved)
    subprocess.run([cli, 'restore', saved / backup.name], check=True)
    check((ROOT / 'password').read_bytes() == password)
    check((ROOT / 'state/server.crt').read_bytes() != prior)
    asyncio.run(inventory())
    handset()


if __name__ == '__main__':
    run()
