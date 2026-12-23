"""Controller-owned call state, fixed voice commands and durable dispatch fences."""
import hashlib
import json
import re
import secrets
import sqlite3
import time
from pathlib import Path

from dialogue import decode, needs_quote
from behavior import Preferences, change
from inventory import check, encode
from owner import plain

WORDS = 'zero one two three four five six seven eight nine ten eleven twelve'.split()
NUMBER = r'(?:[1-9][0-9]{0,2}|' + '|'.join(WORDS[1:]) + ')'
UNCERTAIN = 'Delivery is uncertain. Check the original session. Do not retry automatically.'


def receipt(state):
    return {'accepted': 'Accepted by the agent. Completion unknown.',
            'submitted_unconfirmed': 'Submitted. Acceptance and completion unconfirmed.'}.get(state, UNCERTAIN)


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
    proposal = re.fullmatch(prefix + rf'preview (?:phone )?settings from session ({NUMBER})[.?!]?', text, re.I)
    if proposal:
        return 'preview', number(proposal[1]), None
    setting = change(text)
    if setting is not None:
        return 'settings', None, setting
    text = text.lower().rstrip('.?!')
    if text in ('what are my agents doing', 'window status', 'agent overview'):
        return 'windows', None, 'windows'
    if re.fullmatch(prefix + r'(?:goodbye|good bye|hang up|end (?:the )?call)', text):
        return 'hangup', None, None
    if text in ('delivery status', 'last instruction status'):
        return 'delivery', None, None
    if text in ('more', 'next page', 'continue listing', 'previous page', 'repeat page'):
        return 'page', None, text
    if re.fullmatch(prefix + r'(?:(?:list|show|what are) (?:my |the )?)?groups', text):
        return 'groups', None, None
    group = re.fullmatch(prefix + r'(?:list |show )?sessions (?:in|for) (?:group )?(.+)', text)
    if group:
        return 'group', None, group[1]
    if text in ('what is selected', "what's selected", 'current session', 'which session is selected'):
        return 'current', None, None
    step = re.fullmatch(prefix + r'(?:select |open )?(?:the )?(next|previous) session', text)
    if step:
        return 'step', None, step[1]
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


def direct_match(proposal, words, focused):
    """Compare two readings of this turn without using the model to resolve identities."""
    action, slot, arg = proposal
    words = plain(words)
    if words.endswith('?') or re.search(
            r'\b(?:actually|scratch that|correction|i meant|make that|never mind)\b', words, re.I):
        return None
    if action == 'settings':
        return proposal if command(words) == proposal else None
    if slot is None:
        if not focused:
            return None
        match = re.fullmatch(r'(?:please[, ]+)?(?:tell|instruct) '
                             r'(?:it|that one|the selected session)[:,]? (.+)', words, re.I)
        if not match:
            return None
        message = plain(match[1])
    else:
        parsed, number, message = command(words)
        if parsed != 'send' or number != slot:
            return None
    if (message not in (arg, arg + '.') or
            re.search(r'\b(?:tell|instruct) (?:session|it|that one)\b', message, re.I)):
        return None
    return action, slot, message


class Ledger:
    def __init__(self, path):
        self.root = None if str(path) == ':memory:' else Path(path).parent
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
        self.preferences = Preferences(ledger.root)
        self.catalog = None
        self.page = None
        self.seen = set()
        self.focus = None
        self.last_turn = 0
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

    def present(self, lines, offset=0):
        self.page = lines, offset
        size = self.preferences.current.page
        result = lines[offset:offset + size]
        if len(lines) > offset + size:
            result = result + ['Say next page for more.']
        return '\n'.join(result)

    async def respond(self, item, text, *, tool=None, direct=False, words=None, turn=None):
        check(self.live() and not self.busy and re.fullmatch('[a-zA-Z0-9_-]{1,128}', item))
        check(item not in self.seen and len(self.seen) < 200)
        self.seen.add(item)
        self.busy = True
        focused = self.focus is not None and self.focus == self.target
        self.focus = None
        try:
            if direct:
                check(tool is not None and text is None)
                check(type(turn) is int and self.last_turn < turn <= 200)
                focused = focused and turn == self.last_turn + 1
                self.last_turn = turn
            if tool is None:
                action, slot, arg = command(text)
            else:
                check(type(tool) is dict and set(tool) == {'name', 'arguments'})
                action, slot, arg = decode(tool['name'], tool['arguments'])
                if direct:
                    if needs_quote(tool):
                        if action == 'send' and slot is None and not focused:
                            return 'Which session? Select a session by number first.'
                        match = direct_match((action, slot, arg), words, focused) if words else None
                        if not match:
                            return 'Request unclear. No change made. Please repeat the complete request.'
                        action, slot, arg = match
                    else:
                        check(words is None)
                elif needs_quote(tool):
                    if text is None:
                        return 'This mode only supports browsing and previews.'
                    parsed = command(text)
                    # Keep the transcription, including its punctuation. Only tolerate
                    # an automatic sentence-final period missing from the proposal.
                    if action == 'send' and parsed == ('send', slot, arg + '.'):
                        arg = parsed[2]
                    if parsed != (action, slot, arg):
                        return 'Request unclear. No change made.'
                    action, slot, arg = parsed
            if action == 'clarify':
                return 'Please clarify the action and use a session number if needed.'
            if action == 'delivery':
                row = self.ledger.db.execute(
                    'SELECT state FROM delivery WHERE thread=? ORDER BY rowid DESC LIMIT 1',
                    (self.thread,)).fetchone()
                if not row:
                    return 'No instruction recorded in this thread.'
                return receipt(row[0])
            if action == 'settings':
                before = self.preferences.current
                result = self.preferences.respond(arg)
                if self.preferences.current != before:
                    self.page = None
                return result
            self.preferences.just_saved = False
            if action == 'hangup':
                self.closed = True
                return ''
            if action == 'page':
                if self.page is None:
                    return 'List sessions, groups or windows first.'
                lines, offset = self.page
                size = self.preferences.current.page
                shift = {'previous page': -size, 'repeat page': 0}.get(arg, size)
                if not 0 <= offset + shift < len(lines):
                    return 'No more pages in that direction.'
                return self.present(lines, offset + shift)
            if action == 'help':
                return ('Say list groups, sessions in a group, next page, waiting windows, select session two, '
                        'read session two, or tell session two followed by a message. '
                        'Say preview settings for options.')
            if action == 'windows':
                result = await self.channel.request(self.request(action, item), self.live)
                filters = {f for f in ('waiting', 'working', 'unread') if f in arg}
                if 'spinner' in arg:
                    filters.add('working')
                check(self.live())
                rows = [w for w in result['windows'] if not filters or filters.intersection(w['states'])]
                names = self.preferences.current.windows(rows)
                return self.present(names or ['No matching windows.'])
            rows = await self.lookup()
            check(self.live())
            if action == 'current':
                for i, row in enumerate(rows, 1):
                    if row and row['target'] == self.target:
                        self.focus = self.target
                        return f"Session {i} {row['provider']} {row['label']}."
                return 'No available session selected.'
            if action == 'step':
                current = next((i for i, row in enumerate(rows) if row and row['target'] == self.target), None)
                if current is None:
                    return 'Select a session by number first.'
                step = 1 if arg == 'next' else -1
                slot = next((i + 1 for i in range(current + step, len(rows) if step == 1 else -1, step)
                             if rows[i]), None)
                if slot is None:
                    return 'No more sessions in that direction.'
                action = 'select'
            if action == 'groups':
                counts = {}
                for row in rows:
                    if row:
                        for group in set(row['groups']):
                            counts[group] = counts.get(group, 0) + 1
                return self.present([f'{g}, {counts[g]}' for g in sorted(counts, key=str.casefold)]
                                    or ['No verified groups.'])
            if action in ('list', 'group', 'search'):
                lines = []
                for i, row in enumerate(rows, 1):
                    if row is None:
                        continue
                    if action == 'search':
                        matches = any(arg.casefold() in field.casefold()
                                      for field in [row['label'], *row['groups']])
                    else:
                        matches = action == 'list' or any(
                            group.casefold() == arg.casefold() for group in row['groups'])
                    if matches:
                        name = f"{row['provider']} {row['label']}"
                        groups = ', '.join(row['groups']) or 'no verified group'
                        selected = ' selected' if row['target'] == self.target else ''
                        if self.preferences.current.detail == 'names':
                            lines.append(f"Session {i} {row['label']}{selected}")
                        else:
                            lines.append(f'Session {i} {name} in {groups}{selected}')
                return self.present(lines or ['No matching sessions.' if action != 'list'
                                              else 'No enrolled sessions available.'])
            if slot is not None:
                check(0 < slot <= len(rows))
                row = rows[slot - 1]
            else:
                row = next((r for r in rows if r and r['target'] == self.target), None)
            check(row is not None)
            if action == 'preview':
                # Use the same enrolled, live, two-phase read as ordinary history.
                # Preview must never change the selected recipient.
                request = self.request('read', item, target=row['target'], index=1)
                reply = await self.channel.request(request, self.live)
                check(self.live())
                before = self.preferences.current
                result = self.preferences.from_reply(reply)
                if self.preferences.current != before:
                    self.page = None
                return result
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
            if action == 'select':
                self.focus = self.target
            if action == 'read':
                return ('Clipped reply. ' if reply['clipped'] else 'Reply. ') + reply['text']
            if action == 'send':
                return receipt(state)
            return 'Selected ' + row['label']
        except Exception:
            return 'Session unavailable. Ask for the current list.'
        finally:
            self.busy = False
