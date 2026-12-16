"""Controller-owned call state, fixed voice commands and durable dispatch fences."""
import hashlib
import json
import json
import re
import secrets
import sqlite3
import time

from inventory import check, encode
from owner import plain

WORDS = 'zero one two three four five six seven eight nine ten eleven twelve'.split()
NUMBER = r'(?:[1-9][0-9]{0,2}|' + '|'.join(WORDS[1:]) + ')'
UNCERTAIN = 'Delivery is uncertain. Check the original session. Do not retry automatically.'


def number(token):
    token = token.lower()
    return int(token) if token.isdigit() else WORDS.index(token)


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def command(text):
    """Only explicit anchored user transcription can produce a send."""
    text = plain(text.strip())
    prefix = r'(?:please[, ]+)?'
    send = re.fullmatch(prefix + rf'(?:tell|instruct) session ({NUMBER})[:,]? (.+)', text, re.I)
    if send:
        return 'send', number(send[1]), plain(send[2])
    text = text.lower().rstrip('.?!')
    read = re.fullmatch(prefix + rf'read (?:the )?(?:(last|previous) reply (?:from|of) )?'
                       rf'(?:session ({NUMBER})|it)(?: again)?', text)
    if read:
        return 'read', number(read[2]) if read[2] else None, 2 if read[1] == 'previous' else 1
    select = re.fullmatch(prefix + rf'(?:select|open) session ({NUMBER})', text)
    if select:
        return 'select', number(select[1]), None
    if re.search(r'\b(?:windows?|waiting|unread|working|spinners?)\b', text):
        return 'windows', None, text
    if re.search(r'\b(?:groups?|sessions?|agents?|list)\b', text):
        return 'list', None, None
    return 'help', None, None


class Ledger:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=1)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS phone (
          id INTEGER PRIMARY KEY CHECK(id=1), thread TEXT, target TEXT, locked INTEGER NOT NULL,
          slots TEXT
        ) STRICT;
        INSERT OR IGNORE INTO phone VALUES (1,NULL,NULL,0,NULL);
        CREATE TABLE IF NOT EXISTS delivery (
          operation TEXT PRIMARY KEY, thread TEXT NOT NULL, content TEXT NOT NULL,
          state TEXT NOT NULL, created INTEGER NOT NULL, UNIQUE(thread, content)
        ) STRICT;
        """)

    def unlocked(self):
        return self.db.execute('SELECT locked FROM phone').fetchone() == (0,)

    def stop(self):
        with self.db:
            self.db.execute('UPDATE phone SET locked=1 WHERE id=1')

    def begin(self, resume):
        check(self.unlocked())
        thread, target = self.db.execute('SELECT thread,target FROM phone').fetchone()
        if not resume or thread is None:
            thread, target = secrets.token_hex(32), None
            with self.db:
                self.db.execute('UPDATE phone SET thread=?,target=NULL,slots=NULL', (thread,))
        return thread, target

    def slots(self, thread, rows):
        with self.db:
            order = json.dumps([r['target'] for r in rows])
            self.db.execute('UPDATE phone SET slots=? WHERE slots IS NULL AND thread=? AND locked=0',
                            (order, thread))
            stored = self.db.execute('SELECT slots FROM phone WHERE thread=? AND locked=0',
                                     (thread,)).fetchone()
            check(stored is not None)
            return json.loads(stored[0])

    def select(self, thread, target):
        with self.db:
            check(self.db.execute('UPDATE phone SET target=? WHERE thread=? AND locked=0',
                                  (target, thread)).rowcount == 1)

    def claim(self, thread, request):
        content = digest([thread, request['target'], request['message']])
        with self.db:
            return self.db.execute("""
                INSERT OR IGNORE INTO delivery
                SELECT ?,thread,?,'outcome_unknown',? FROM phone WHERE thread=? AND locked=0
            """, (request['operation'], content, int(time.time()), thread)).rowcount == 1

    def finish(self, operation, state):
        check(state in ('accepted', 'submitted_unconfirmed', 'outcome_unknown'))
        with self.db:
            check(self.db.execute("""UPDATE delivery SET state=?
                WHERE operation=? AND state='outcome_unknown'""", (state, operation)).rowcount == 1)


class Call:
    def __init__(self, ledger, channel, resume, connected):
        self.ledger, self.channel, self.connected = ledger, channel, connected
        self.thread, self.target = ledger.begin(resume)
        self.identity = secrets.token_hex(32)
        self.catalog = None
        self.seen = set()
        self.closed = False
        self.busy = False
        self.deadline = time.monotonic() + 600

    def live(self):
        return (not self.closed and self.connected() and self.ledger.unlocked()
                and time.monotonic() < self.deadline)

    def request(self, action, item, **fields):
        return dict(operation='job_' + digest([self.identity, item, action]), action=action, **fields)

    async def lookup(self):
        rows = (await self.channel.request(self.request('list', 'catalog'), self.live))['sessions']
        if self.catalog is None:
            self.catalog = self.ledger.slots(self.thread, rows)
        # Freeze ordinals for this call and mark departed targets unavailable.
        live = {r['target']: r for r in rows}
        return [live.get(ref) for ref in self.catalog]

    async def respond(self, item, text):
        check(self.live() and not self.busy and re.fullmatch('[a-zA-Z0-9_-]{1,128}', item))
        check(item not in self.seen and len(self.seen) < 200)
        self.seen.add(item)
        self.busy = True
        try:
            action, slot, arg = command(text)
            if action == 'help':
                return ('Say list sessions, list waiting windows, select session two, '
                        'read session two, or tell session two followed by a message.')
            if action == 'windows':
                result = await self.channel.request(self.request(action, item), self.live)
                filters = {f for f in ('waiting', 'working', 'unread') if f in arg}
                if 'spinner' in arg:
                    filters.add('working')
                names = [f"{', '.join(w['groups'])} {w['label']} {w['agent']} {', '.join(w['states'])}"
                         for w in result['windows'] if not filters or filters.intersection(w['states'])]
                return '\n'.join(names) or 'No matching windows.'
            rows = await self.lookup()
            check(self.live())
            if action == 'list':
                lines = []
                for i, row in enumerate(rows, 1):
                    if row is not None:
                        name = f"{row['provider']} {row['label']}"
                        groups = ', '.join(row['groups']) or 'no verified group'
                        selected = ' selected' if row['target'] == self.target else ''
                        lines.append(f'Session {i} {name} in {groups}{selected}')
                return '\n'.join(lines) or 'No enrolled sessions available.'
            if slot is not None:
                check(0 < slot <= len(rows))
                row = rows[slot - 1]
            else:
                row = next((r for r in rows if r and r['target'] == self.target), None)
            check(row is not None)
            request = self.request(action, item, target=row['target'])
            if action == 'send':
                request['message'] = arg
                if not self.ledger.claim(self.thread, request):
                    return 'Duplicate or locked. No new instruction submitted.'
            elif action == 'read':
                request['index'] = arg
            try:
                reply = await self.channel.request(request, self.live)
                check(self.live())
                state = reply['state']
                if action == 'send':
                    self.ledger.finish(request['operation'], state)
                    if state == 'outcome_unknown':
                        return UNCERTAIN
                elif action == 'read':
                    check(state == 'reply')
                else:
                    check(state == 'selected')
            except Exception:
                return UNCERTAIN if action == 'send' else 'Selection or reply unavailable.'
            self.ledger.select(self.thread, row['target'])
            self.target = row['target']
            if action == 'read':
                return ('Clipped reply. ' if reply['clipped'] else 'Reply. ') + reply['text']
            if action == 'send':
                return ('Accepted by the agent. Completion unknown.' if state == 'accepted'
                        else 'Submitted. Acceptance and completion unconfirmed.')
            return 'Selected ' + row['label']
        except Exception:
            return 'Session unavailable. Ask for the current list.'
        finally:
            self.busy = False
