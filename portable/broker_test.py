"""Invoked only by the synthetic native WebSocket fixture in the broker test."""
import asyncio
from pathlib import Path
import secrets
import sys

from inventory import check
from owner import Owner, _exchange
from phone import Call, Ledger


class Local:
    def __init__(self, path):
        check(path.name == 'test.sock' and path.parent.name.startswith('ta-broker-'))
        self.owner = Owner(secrets.token_hex(32), lambda route, data=None: _exchange(path, route, data))

    async def request(self, data, live):
        async def authorize():
            check(live())
        return await self.owner.execute(data, authorize)


async def main():
    db = Ledger(':memory:')
    call = Call(db, Local(Path(sys.argv[1])), False, lambda: True)
    check('Fixture' in await call.respond('a', 'list sessions'))
    reply = await call.respond('b', 'read session one')
    check('progress' in reply and 'secret' not in reply)
    message = 'Tell session one: List the apples.'
    check('Accepted' in await call.respond('c', message))
    check('Duplicate' in await call.respond('d', message))
    db.db.close()


if __name__ == '__main__':
    asyncio.run(main())
