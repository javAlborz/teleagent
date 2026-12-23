"""Offline transcript rehearsal. No phone, provider, credentials or agents."""
import asyncio
from pathlib import Path
import sys
import tempfile

from behavior import operator
from phone import Call, Ledger


class Fixtures:
    async def request(self, data, live):
        if data['action'] == 'windows':
            windows = [('Orchard', 'working'), ('Studio', 'idle'), ('Atlas', 'waiting'),
                       ('Weather', 'unread'), ('Garden', 'waiting')]
            return dict(windows=[dict(label=name, agent='codex', groups=['Demo'], states=[state])
                                 for name, state in windows])
        if data['action'] == 'list':
            return dict(sessions=[dict(label=name, provider='claude', groups=['Demo'], target=name)
                                  for name in ('Compass', 'Harbor')])
        raise ValueError('No native operations in the offline preview')


async def rehearse(lines, proposal=None):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        if proposal is not None:
            operator('propose', root, proposal)
        ledger = Ledger(root / 'phone.db')
        try:
            call = Call(ledger, Fixtures(), False, lambda: True)
            for i, line in enumerate(lines):
                if not line.strip():
                    continue
                reply = await call.respond(str(i), line.strip())
                if call.closed:
                    break
                print(reply, flush=True)
        finally:
            ledger.db.close()


if __name__ == '__main__':
    if len(sys.argv) > 2:
        sys.exit('Usage: python3 -B preview.py [profile.json]')
    print('Offline example. Try list windows, preview proposed settings, or names only.')
    if len(sys.argv) == 2:
        with Path(sys.argv[1]).open('rb') as proposal:
            asyncio.run(rehearse(sys.stdin, proposal))
    else:
        asyncio.run(rehearse(sys.stdin))
