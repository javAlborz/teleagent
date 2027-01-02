"""Controller-owned call state, fixed voice commands and durable dispatch fences."""
import asyncio
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from typing import NamedTuple

from dialogue import CONFIRM, HELP, REASONS, added, agreed, assent, decode, dropping, leaving, needs_quote, redirected
from behavior import Preferences, Profile, change
from inventory import check, encode, save
from owner import BROKER_CODE, HEX, PRESSURE, plain

WORDS = 'zero one two three four five six seven eight nine ten eleven twelve'.split()
NUMBER = r'(?:[1-9][0-9]{0,2}|' + '|'.join(WORDS[1:]) + ')'
UNCERTAIN = 'Delivery is uncertain. Check the original session. Do not retry automatically.'
REFUSED = 'Nothing was sent. The session could not take it right now.'
NOT_STARTED = 'Nothing was started. It did not work right now.'
RETRY_DELAYS = (2, 4)
REFUSALS = {
    PRESSURE: 'The host is too busy.',
    'OWNER_HOST_DISK_PRESSURE': 'The host is low on disk space.',
    'OWNER_BROKER_BUSY': 'The session broker is busy.',
    'OWNER_SESSION_PANIC_LOCKED': 'The session broker is locked.',
    'OWNER_SESSION_TURN_CHANGED': 'The session moved on.',
    'OWNER_SESSION_IDENTITY_CHANGED': 'The session identity changed.',
    'PLAN_CHANGED': 'The session changed while I was waiting.',
}


def refusal(code):
    return 'Nothing was sent. ' + REFUSALS[code] if code in REFUSALS else REFUSED


def receipt(state):
    return {'accepted': 'Accepted by the agent. Completion unknown.',
            'submitted_unconfirmed': 'Submitted. Acceptance and completion unconfirmed.'}.get(state, UNCERTAIN)


def status(state):
    """The same for the model that talks with the caller."""
    return {'accepted': 'It arrived. The session has it. Whether the work is done is unknown.',
            'submitted_unconfirmed': 'Sent. That session does not confirm, so only its next message shows that it arrived.'
            }.get(state, UNCERTAIN)


STATES = ('waiting', 'is waiting for you'), ('working', 'is working'), ('unread', 'has finished'), ('idle', 'is quiet')
# The same for the model, which speaks to the caller itself.
KNOWN = dict(waiting='waiting for the caller', working='working', unread='finished', idle='quiet')


def doing(states):
    """What a window shows now, most urgent first. It can wait for the caller and still be working."""
    now = [state for state in ('waiting', 'working') if state in states]
    return now or [state for state in ('unread', 'idle') if state in states][:1]


def number(token):
    token = token.lower()
    return int(token) if token.isdigit() else WORDS.index(token)


def approves(heard, session):
    """Whether every word agrees and any session named is the one in the draft."""
    yes, spoken = agreed(heard)
    return yes and (spoken is None or bool(re.fullmatch(NUMBER, spoken)) and number(spoken) == session)


class Draft(NamedTuple):
    """One proposed instruction, or one session to start with it. It lives in this call only and never changes in place."""
    key: str
    session: int | str | None  # The number, "new" for a session to start, or nothing while that is open.
    target: str | None
    label: str | None
    message: str
    sent: int
    expires: float
    unchanged: bool = False
    refused: bool = False
    early: bool = False
    start: dict | None = None
    reason: str | None = None

    def about(self):
        """The recipient for the model that listens."""
        return f"{self.label}, a new {self.start['agent']} session in {self.start['group']}" if self.start else self.label

    def lost(self):
        """What the next call says about it when this one ends first."""
        return (f'The new session {self.label} was not started.' if self.start else
                f"Your last message {f'for {self.label} ' if self.label else ''}was not sent.")

    def unsent(self):
        """Only the wording for a future call. No recipient ID or readback key survives."""
        if time.monotonic() <= self.expires:
            return dict(to=self.about(), message=self.message, note=self.lost())

    def confirm(self):
        return CONFIRM.replace('send', 'start', 1) if self.start else CONFIRM

    def plus(self, words):
        return self.message + ('' if self.message[-1] in '.?!' else '.') + ' ' + words

    def aloud(self):
        if self.session is None:
            return 'Which session should get it?'
        end = '' if self.message[-1] in '.?!' else '.'
        again = ('You already sent this. ', ' again') if self.sent else ('', '')
        note = ('I have not changed it. ', ' as it is') if self.unchanged else ('', '')
        if self.refused:
            note = ((NOT_STARTED if self.start else refusal(self.reason)) + ' ', ' now')
        if self.early and not note[0]:
            note = ('First the whole message. ', '')
        # Never end with the word that sends. A loudspeaker could return it to the phone.
        if self.start:
            return (f"{note[0]}New {self.start['agent']} session in {self.start['group']}, called {self.label}. "
                    f'Its first task: {self.message}{end} Shall I start it{note[1]}?')
        return (f'{note[0]}{again[0]}To session {self.session}, {self.label}: {self.message}{end} '
                f'Shall I send it{again[1]}{note[1]}?')


def flat(text):
    """Compare names as spoken. "Desk three" is the session called desk3."""
    text = re.sub(r'\b(?:' + '|'.join(WORDS) + r')\b', lambda m: str(WORDS.index(m[0])), text.casefold())
    return re.sub('[^a-z0-9]', '', text)


def several(count, thing):
    return f'{count} {thing}' + ('' if count == 1 else 's')


def listed(names):
    return ' and '.join(filter(None, [', '.join(names[:-1]), names[-1]]))


def ungrouped(rows):
    """Say which sessions the group list leaves out."""
    names = [row['label'] for row in rows if row and not row['groups']]
    return (f"{listed(names) if len(names) < 5 else several(len(names), 'session')} {'is' if len(names) == 1 else 'are'} "
            'in no group that I can see.') if names else ''


def pairs(windows, rows):
    """Map a session to the one window that shares its name. Only for telling, never for sending."""
    def name(row):
        return row['label'].casefold()
    shown, known = Counter(map(name, windows)), Counter(name(r) for r in rows if r)
    single = {name(w): w for w in windows if shown[name(w)] == 1}
    return {r['target']: single[name(r)] for r in rows if r and known[name(r)] == 1 and name(r) in single}


def named(name, rows):
    """Find sessions by a spoken name. The readback always states which one was found."""
    short = re.sub(r'\b(?:the|my|agent|session|project|group|one)\b', ' ', name.casefold())
    wanted = [w for w in dict.fromkeys([flat(short), flat(name)]) if len(w) > 2 and flat(short)]
    fields = {}
    for i, row in enumerate(rows, 1):
        if row:
            fields[i] = [{flat(p) for field in whole for p in [field, *re.split('[^a-zA-Z0-9]+', field)] if p == field or len(p) > 3}
                         for whole in ([row['label']], [row['provider'], *row['groups']])]
    # Prefer an exact name, then a longer or shorter form such as "infra", then a near miss.
    for test in (lambda a, b: a == b,
                 lambda a, b: a in b or (len(b) > 3 and a.startswith(b)),
                 lambda a, b: SequenceMatcher(None, a, b).ratio() >= .8):
        own, others = ([i for i, names in fields.items() if any(test(w, n) for w in wanted for n in names[k])] for k in (0, 1))
        if own or others:
            # A session called garden wins over others that only belong to the garden project.
            return [i for i in own if flat(rows[i - 1]['label']) in wanted] or own or others
    return []


def find(name, rows):
    """Return (slot, None) for one matching session, or (None, question)."""
    found = named(name, rows)
    if len(found) == 1:
        return found[0], None
    if found:
        names = '. '.join(f"Session {i}, {rows[i - 1]['label']}" for i in found[:5])
        return None, f'More than one session matches. {names}. Which number?'
    return None, 'I could not find that session. Which number should get it?'


def spoken(text, full=False):
    """Turn a written reply into sentences. Markup is only noise when read aloud."""
    text = re.sub(r'(?s)```[^\n`]*\n(.*?)(?:```|$)', r'\n\1\n' if full else '\nThere is a code block here.\n', text)
    text = re.sub(r'\[([^\]\n]+)\]\([^)\s]+\)', r'\1', text)
    text = re.sub(r'https?://([^/\s)>]+)[^\s)>]*', r'a link to \1', text)
    lines, written = [], [line for line in text.splitlines() if line.strip()]
    options = next((i for i, line in enumerate(reversed(written)) if not re.match(r'\s*[-*+]\s', line)), 0)
    if options > 1 and written[-options - 1].rstrip(' *_').endswith('?'):
        # A question that ends in a list offers alternatives. Without their marks they would sound like statements.
        written[1 - options:] = ['- Or: ' + line.lstrip()[1:].lstrip() for line in written[1 - options:]]
    for line in written:
        if re.fullmatch(r'[\s|:*_-]*', line):
            continue
        line = re.sub(r'^\s*(?:#{1,6}|[-*+>])\s+', '', line).replace('**', '').replace('`', '').strip()
        # Keep the number. The caller may answer "option two".
        line = re.sub(r'^(\d+)[.)]\s+', r'\1: ', line)
        if line.startswith('|'):
            line = ', '.join(filter(None, (cell.strip() for cell in line.split('|'))))
        if line:
            lines.append(line if line[-1] in '.!?:;,\u2026' else line + '.')
    return ' '.join(' '.join(lines).split())


def brief(text, words=60):
    """Return (start, rest), split after the last whole sentence that fits."""
    units = re.split(r'(?<=[.!?\u2026])\s+', text)
    count = taken = 0
    for unit in units:
        size = len(unit.split())
        if taken and count + size > words:
            break
        count, taken = count + size, taken + 1
    if count > 2 * words:
        # One endless sentence.
        parts = text.split()
        return ' '.join(parts[:words]), ' '.join(parts[words:])
    rest = ' '.join(units[taken:])
    return (text, '') if len(rest.split()) < 15 else (' '.join(units[:taken]), rest)


def headline(text, words=20):
    """Tell in one breath why a session has news: its closing question, else how it starts."""
    units = re.split(r'(?<=[.!?\u2026])\s+', spoken(text))
    if units[-1].endswith('?'):
        units = units[-1:]
    parts = []
    while units and len(parts) < 4:  # "Done." alone says too little.
        parts += units.pop(0).split()
    return ' '.join(parts) if len(parts) <= words else ' '.join(parts[:words]) + ', and so on.'


def expires(message):
    # Allow time to play every part before the caller can agree.
    return time.monotonic() + 90 + (len(message) // 6 if len(message) > 400 else 0)


def toolong(message, limit=400):
    if len(message) <= limit:
        return None
    words = len(message.split())
    capacity = limit * words // len(message)
    # If even one average word won't fit, estimate with five letters and a space.
    estimate = several(capacity, 'word') + ' of that length' if capacity else f'{limit // 6} typical words'
    return (f"Nothing was sent. Your instruction was too long at about {several(words, 'word')}. "
            f"The limit is {limit} characters, about {estimate}.")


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
        """The numbers of this thread. A number never changes its session. New sessions get the next ones."""
        with self.db:
            stored = self.db.execute('SELECT slots FROM phone WHERE thread=? AND locked=0',
                                     (thread,)).fetchone()
            check(stored is not None)
            known = json.loads(stored[0] or '[]')
            order = list(dict.fromkeys(known + [r['target'] for r in rows]))
            if order != known:
                self.db.execute('UPDATE phone SET slots=? WHERE thread=? AND locked=0', (json.dumps(order), thread))
            return order

    def select(self, thread, target):
        with self.db:
            check(self.db.execute('UPDATE phone SET target=? WHERE thread=? AND locked=0',
                                  (target, thread)).rowcount == 1)

    def earlier(self, thread, target, message):
        """States of identical instructions already recorded in this thread, oldest first."""
        states = []
        while row := self.db.execute('SELECT state FROM delivery WHERE thread=? AND content=?', (
                thread, self.content(thread, target, message, len(states)))).fetchone():
            states.append(row[0])
        return states

    @staticmethod
    def content(thread, target, message, repeat):
        return digest([thread, target, message] + ([repeat] if repeat else []))

    def claim(self, thread, request, repeat=0):
        content = self.content(thread, request['target'], request['message'], repeat)
        with self.db:
            return self.db.execute("""
                INSERT OR IGNORE INTO delivery
                SELECT ?,thread,?,'outcome_unknown',? FROM phone WHERE thread=? AND locked=0
            """, (request['operation'], content, int(time.time()), thread)).rowcount == 1

    def release(self, operation):
        """Forget an instruction that certainly never left, so that the caller can send it again."""
        with self.db:
            check(self.db.execute("DELETE FROM delivery WHERE operation=? AND state='outcome_unknown'",
                                  (operation,)).rowcount == 1)

    def finish(self, operation, state):
        check(state in ('accepted', 'submitted_unconfirmed', 'outcome_unknown'))
        with self.db:
            check(self.db.execute("""UPDATE delivery SET state=?
                WHERE operation=? AND state='outcome_unknown'""", (state, operation)).rowcount == 1)


WEEK = 7 * 86400


def mark(text):
    """Recognise a message again without keeping it."""
    return digest(['message', text])


def ago(seconds):
    """How long ago a call ended, in words for the model."""
    for size, name in ((86400, 'day'), (3600, 'hour'), (60, 'minute')):
        if seconds >= size:
            return several(int(seconds // size), name) + ' ago'
    return 'just now'


class Memory:
    """How the last calls ended, so that the next one can go on from there.

    One small file beside the call journal, with the same rules: seven days, no audio, and no message of an agent.
    Lines and messages of earlier calls carry their own time, so they do not outlive the seven days in a later call.
    Only a digest tells whether a session has written since. A problem with the file never affects a call.
    """
    def __init__(self, root):
        self.path = root and Path(root) / 'calls' / 'last.json'

    def load(self):
        if not self.path:
            return None
        try:
            past, now = json.loads(self.path.read_bytes()), time.time()
            check(set(past) == {'at', 'talk', 'about', 'sent', 'unsent', 'follow'} and 0 <= now - past['at'] < WEEK)
            check(past['unsent'] is None or set(past['unsent']) == {'to', 'message', 'note'})
            check(all(type(seen) is str and type(silent) is bool for _, seen, silent in past['follow']))
            for kind in ('talk', 'sent'):
                past[kind] = [[at, entry] for at, entry in past[kind] if now - at < WEEK]
            return past
        except (OSError, ValueError, TypeError):
            return None

    def trim(self):
        """Let the seven days end on the disk as well, not only for the next call."""
        past = self.load()
        if past is None:
            self.path.unlink(missing_ok=True)
        elif encode(past) != self.path.read_bytes():
            save(self.path, encode(past))

    def save(self, call):
        """Keep the end of this call. One in which the caller said nothing leaves the earlier end in place."""
        if not self.path or not any(line.startswith('caller: ') for _, line in call.story):
            return
        now, past = time.time(), call.past or dict(talk=[], sent=[])
        about = next((row['label'] for row in call.rows if row and row['target'] == call.target), None)
        follow = [[target, watch['seen'], watch['told'] and not watch['new']] for target, watch in call.watches.items() if watch['seen']]
        talk = [*past['talk'], *([[call.began, '(a new call)']] if past['talk'] else []), *call.story]
        try:
            self.path.parent.mkdir(mode=0o700, exist_ok=True)
            save(self.path, encode(dict(
                at=now, talk=talk[-16:], about=about,
                sent=[*past['sent'], *([call.began, dict(sent, message=sent['message'][:1600])] for sent in call.sent if 'to' in sent)][-5:],
                unsent=call.draft.unsent() if call.draft else call.unsent_at_goodbye,
                follow=follow[-5:])))
        except (OSError, TypeError, ValueError):
            print('Call memory unavailable', flush=True)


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
        self.draft = None
        self.unsent_at_goodbye = None
        self.dropped = False
        self.outcome = False
        self.delivery = None
        self.puzzled = 0
        # What is left of the last reply that was read, and the sessions whose messages are awaited.
        self.rest = None
        self.watches = {}
        self.polls = 0
        # What the model may know: the sessions, their groups, what agents wrote and what was sent.
        self.rows, self.places, self.notes, self.review = [], {}, [], None
        # What each session was doing at the last look, and every group. None while the groups are unknown.
        self.states, self.groups = {}, None
        # Sessions started in this call that the host has not listed yet.
        self.started = {}
        # How the last call ended, and the course of this one for the next.
        self.memory = Memory(ledger.root)
        self.past, self.story, self.began = self.memory.load(), [], time.time()
        last = ledger.db.execute('SELECT state FROM delivery WHERE thread=? ORDER BY rowid DESC LIMIT 1', (self.thread,)).fetchone()
        self.sent = [dict(message='(the last one before this call was reconnected)', status=status(last[0]))] if last else []
        # Set when a reply contains an agent's words: how the talk refers to them. Also whether the voice answers itself.
        self.quoting, self.question = None, False
        self.answered = False
        # One request at a time on the session link.
        self.line = asyncio.Lock()
        self.closed = False
        self.busy = False
        self.deadline = time.monotonic() + 1800

    def live(self):
        return (not self.closed and self.connected() and self.ledger.unlocked()
                and time.monotonic() < self.deadline)

    def request(self, action, item, **fields):
        return dict(operation='job_' + digest([self.identity, item, action]), action=action, **fields)

    async def lookup(self, default=None):
        rows = (await self.channel.request(self.request('list', 'catalog'), self.live))['sessions']
        self.catalog = self.ledger.slots(self.thread, rows)
        # Keep ordinals for this call and mark departed targets unavailable.
        live = {r['target']: r for r in rows}
        self.started = {ref: row for ref, row in self.started.items() if ref not in live}
        live.update(self.started)
        slot = None
        if default:
            # A second live session can share the name.
            matches = [r['target'] for r in rows if r['label'].casefold() == default.casefold()]
            if len(matches) == 1 and matches[0] in self.catalog:
                slot = self.catalog.index(matches[0]) + 1
        self.rows = [live.get(ref) for ref in self.catalog]
        return list(self.rows), slot

    async def open(self):
        """Look around once, so that the first sentence can already name any session."""
        rows, _ = await self.lookup()
        await self.placed(rows, 'open')
        await self.regroup()

    async def since(self):
        """Return what the last call left open as (words, how the talk refers to them), or None. Goes on following its sessions."""
        past, words, talk = self.past or dict(follow=[], unsent=None), [], []
        for n, (target, seen, silent) in enumerate(past['follow']):
            # Between two of these a request of the caller may come first.
            async with self.line:
                row = next((row for row in self.rows if row and row['target'] == target), None)
                if not row or target in self.watches:
                    continue
                if not self.preferences.speech.updates:
                    self.follow(self.rows.index(row) + 1, row, sent=silent)
                    self.watches[target]['seen'] = seen
                    continue
                try:
                    reply = await self.channel.request(self.request('read', f'since{n}', target=target, index=1), self.live)
                except Exception:
                    check(self.live())
                    continue
                text = reply['text'] if reply['state'] == 'reply' else ''
                changed = bool(text) and mark(text) != seen
                self.watches[target] = dict(row, slot=self.rows.index(row) + 1, seen=mark(text) if changed else seen, new=changed,
                                            last=None, due=time.monotonic() + 3, sent=silent and not changed, told=silent, stuck=0)
                if changed:
                    self.note(row['label'], reply)
                    words.append(f"{row['label']} says: {headline(text)}")
                    talk.append(f"{row['label']} says: [its last message]")
        opening = 'Since your last call, ' if words else ''
        unsent = ' ' + past['unsent']['note'] if past['unsent'] else ''
        return ((opening + ' '.join(words) + unsent).strip(), (opening + ' '.join(talk) + unsent).strip()) if words or unsent else None

    def note(self, label, reply, earlier=False):
        """Keep what an agent wrote, newest last. Without a reply, keep that there was none."""
        entry = {'from': label, 'text': reply['text'] if reply else None}
        if reply is None:
            entry['problem'] = 'No recent message. It may still be working, or it does not answer.'
        elif reply['clipped']:
            entry['cut off'] = True
        rest = [n for n in self.notes if n['from'] != label or n['text'] not in (None, entry['text'])]
        self.notes = [entry, *rest] if earlier else [*rest, entry]

    def scene(self):
        """What the model gets to know. Names and messages are data in it, and nothing in it can send."""
        homes = {row['target']: row['groups'] or self.places.get(row['target'], []) for row in self.rows if row}
        sessions = [f"{i} {row['label']}, {row['provider']}, in {', '.join(homes[row['target']]) or 'no group that you can see'}"
                    + (', just started and not reachable yet' if row['target'] in self.started else '')
                    + (', the call is about this one now' if row['target'] == self.target else '')
                    for i, row in enumerate(self.rows, 1) if row]
        # An older message must not pass for the answer to what was just sent.
        silent = [w['label'] for w in self.watches.values() if w['told'] and not w['new']]
        messages = [dict(n, older='Written before the last message that was sent to it. It has not answered yet.')
                    if n['from'] in silent else n for n in self.notes[-8:]]
        now = []
        for row in filter(None, self.rows):
            found = doing(self.states.get(row['target'], []))
            if row['label'] in silent and found and found[0] in ('unread', 'idle'):
                # Its window shows the work before that message as finished until someone looks at it.
                now.append(f"{row['label']} has not answered the last message to it yet, so it is unknown whether that is done")
            elif found:
                now.append(f"{row['label']} is {' and '.join(KNOWN[s] for s in found)}")
        scene = dict(sessions=sessions[:64], now=now[:64], messages=messages, sent=self.sent[-5:])
        if self.past:
            scene['before'] = {'the last call ended': ago(time.time() - self.past['at']), 'it was about': self.past['about'],
                               'talk': [line for _, line in self.past['talk']], 'sent': [sent for _, sent in self.past['sent']],
                               'not sent': self.past['unsent'] and {k: self.past['unsent'][k] for k in ('to', 'message')}}
        if self.draft:
            scene['draft'] = f"For {self.draft.about()}: {self.draft.message} (not {'started' if self.draft.start else 'sent'} yet)"
        if self.groups is not None:
            used = Counter(group for home in homes.values() for group in home)
            scene['groups'] = [f"{group}, {several(used[group], 'session') if used[group] else 'no sessions'}" for group in self.groups]
        if self.review:
            scene['overview'] = self.review
        if len(encode(scene)) > 30000:
            # This call comes first.
            scene.pop('before', None)
        while scene['messages'] and len(encode(scene)) > 30000:
            scene['messages'] = scene['messages'][1:]
        while scene['sent'] and len(encode(scene)) > 30000:
            scene['sent'] = scene['sent'][1:]
        return scene

    def tell(self, row, reply, which):
        """Speak an agent's words. Only the start, unless the caller asked for all of it."""
        self.quoting = f"{row['label']} says: [its {'message before the last' if which == 'previous' else 'last message'}]"
        text, more = spoken(reply['text'], which == 'full'), ''
        if which == 'full':
            self.rest = None
        else:
            text, rest = brief(text)
            self.rest = (row, rest, reply['clipped']) if rest else None
            more = ' There is more. Say read the rest.' if rest else ''
        if reply['clipped'] and not more:
            more = ' The end is missing. It is too long for the phone.'
        return f"{row['label']} {'said before that' if which == 'previous' else 'says'}: {text}{more}"

    def follow(self, slot, row, sent=False):
        # Keep what was seen. The answer to an earlier instruction may still be unread.
        seen = self.watches.get(row['target'], {}).get('seen')
        self.watches[row['target']] = dict(row, slot=slot, seen=seen, new=False, last=None, due=0, sent=sent, told=sent, stuck=0)

    async def poll(self, watch):
        """Return a followed session's next message once it stops changing, else None.

        A busy session can have no message in the broker's view. Whatever appears after that is new.
        """
        self.polls += 1
        self.quoting = None
        watch['due'] = time.monotonic() + 15
        # Let a started read finish. Dropping it halfway would close the link to every session.
        work = asyncio.ensure_future(self.channel.request(
            self.request('read', f'watch{self.polls}', target=watch['target'], index=1), self.ledger.unlocked))
        work.add_done_callback(lambda done: done.cancelled() or done.exception())
        reply = await asyncio.shield(work)
        watch['due'] = time.monotonic() + 3
        text = reply['text'] if reply['state'] == 'reply' else ''
        settled, watch['last'] = watch['last'] == text, text
        if watch['seen'] is None:
            watch['seen'] = mark(text)
        if not text or mark(text) == watch['seen'] or not settled:
            return await self.stuck(watch)
        watch.update(seen=mark(text), new=True, sent=False)
        self.note(watch['label'], reply)
        return f"New message from session {watch['slot']}. " + self.tell(watch, reply, 'last')

    async def stuck(self, watch):
        """Say once when a session that was just told something waits for an answer on its own screen."""
        if not watch['sent']:
            return None
        windows = (await self.channel.request(
            self.request('windows', f'watch{self.polls}'), self.ledger.unlocked))['windows']
        window = pairs(windows, [watch]).get(watch['target'])
        # Twice in a row. The first look can still show a question from before the instruction.
        watch['stuck'] = watch['stuck'] + 1 if window and 'waiting' in window['states'] else 0
        if watch['stuck'] < 2:
            return None
        watch['sent'] = False
        return f"{watch['label']} is waiting for an answer on its screen. I cannot give that by phone."

    def seen_in(self, windows, rows):
        """Remember the group and the state of every session that has a window."""
        mates = pairs(windows, rows)
        self.places = {target: window['groups'] for target, window in mates.items()}
        self.states = {target: window['states'] for target, window in mates.items()}
        return mates

    def crowd(self, name):
        """Whether a name stands for a group or a kind of agent. A session with that name comes first."""
        short = re.sub(r'\b(?:the|my|all|agent|session|group)s?\b', ' ', name.casefold())
        rows, wanted = [row for row in self.rows if row], {flat(name), flat(short)} - {''}
        places = [self.groups or [], *self.places.values(), *(row['groups'] for row in rows)]
        return (not wanted & {flat(row['label']) for row in rows}
                and bool(wanted & {flat(word) for word in [*sum(places, []), *(row['provider'] for row in rows)]}))

    async def placed(self, rows, item):
        """Add the group of its window where a session has none of its own."""
        windows = (await self.channel.request(self.request('windows', item), self.live))['windows']
        self.seen_in(windows, rows)
        return [row and dict(row, groups=row['groups'] or self.places.get(row['target'], [])) for row in rows]

    def present(self, lines, offset=0, size=None):
        size = size or self.preferences.current.page
        self.page = lines, offset, size
        result = lines[offset:offset + size]
        if len(lines) > offset + size:
            result = result + ['Say next page for more.']
        return '\n'.join(result)

    async def overview(self, item, group):
        """Every session by urgency, with one sentence from those that have news. None for an unknown group."""
        windows = (await self.channel.request(self.request('windows', item), self.live))['windows']
        rows, _ = await self.lookup()
        mates = self.seen_in(windows, rows)
        found = [dict(w, row=next((r for r in rows if r and mates.get(r['target']) is w), None)) for w in windows]
        shown = [f['row']['target'] for f in found if f['row']]
        found += [dict(label=r['label'], groups=r['groups'], states=['unknown'], row=r)
                  for r in rows if r and r['target'] not in shown]
        if group:
            found = [f for f in found if any(flat(g) == flat(group) for g in f['groups'])]
            if not found:
                return None
        parts = {'waiting': [], 'unread': [], 'working': [], 'idle': [], 'unknown': []}
        for f in found:
            order = ('waiting', 'working', 'unread', 'idle')
            parts[next((state for state in order if state in f['states']), 'unknown')].append(f)

        def place(f):
            return f" in {f['groups'][0]}" if f['groups'] and not group else ''
        lines, quoted = [] if parts['waiting'] else ['Nobody needs you.'], False
        for n, f in enumerate(parts['waiting'] + parts['unread']):
            line = f"{f['label']}{place(f)} {'needs you' if f in parts['waiting'] else 'has finished'}{' and is still working' if 'working' in f['states'] else ''}."
            if f['row'] and n < 5:
                reply = await self.channel.request(
                    self.request('read', f'{item}-{n}', target=f['row']['target'], index=1), self.live)
                if reply['state'] == 'reply' and spoken(reply['text']):
                    self.note(f['label'], reply)
                    quoted = True
                    line += ' It says: ' + headline(reply['text'])
            lines.append(line)
        for state, title in (('working', 'Working'), ('idle', 'Quiet'), ('unknown', 'State unknown')):
            places = {}
            for f in parts[state]:
                places.setdefault(place(f), []).append(f['label'])
            if places:
                lines.append(f"{title}: {', '.join(listed(names) + where for where, names in places.items())}.")
        lost = [f['label'] for f in found if not f['row']]
        if lost:
            lines.append(f'I can see but not reach {listed(lost)}.')
        check(self.live())
        if quoted:
            self.quoting = '[the overview]'
        self.review = '\n'.join(lines)[:4000]
        return self.present(lines, size=12)

    async def spots(self):
        """The groups a new session can go in and the names in use. Nothing where sessions cannot be started."""
        found = await self.channel.request(self.request('places', 'catalog'), self.live)
        self.groups = found.get('groups', self.groups)
        return found

    async def regroup(self):
        """Look which groups there are. Without an answer the phone knows only those of the sessions."""
        try:
            await self.spots()
        except Exception:
            check(self.live())

    async def plan(self, agent, group, name, message):
        """Hold a new session until the caller has heard the plan and agreed. Nothing is started."""
        message = plain(message.replace('\u2019', "'"))
        if flat(message) in ('none', 'unknown'):
            return 'What should its first task be?'
        if long := toolong(message):
            return long
        found = await self.spots()
        if 'groups' not in found:
            return 'I cannot start sessions on that computer.'
        await self.lookup()
        check(self.live())
        if flat(group) in ('unknown', 'none'):
            # Put it beside what the call is about. The readback says where.
            row = next((r for r in self.rows if r and r['target'] == self.target), None)
            group = (row and (row['groups'] or self.places.get(self.target)) or [''])[0]
        match = [g for g in found['groups'] if flat(g) == flat(group)] or [found['groups'][i - 1] for i in named(
            group, [dict(label=g, provider='', groups=[]) for g in found['groups']])]
        if len(match) != 1:
            return (f'I see no group called {group}. ' if group and not match else '') + (
                f"Which group should it go in? There is {listed(match or found['groups'])}.")
        label = re.sub('[^a-zA-Z0-9]+', '-', name)[:30].strip('-')
        if not label or flat(label) in ('unknown', 'none'):
            return 'What should I call it?'
        if flat(label) in [flat(n) for n in [*found['names'], *(r['label'] for r in self.rows if r)]]:
            return f'There already is a session called {label}. What should I call the new one?'
        start = dict(agent=agent, group=match[0], name=label)
        target = digest(['start', start])
        earlier = self.ledger.earlier(self.thread, target, message)
        if 'outcome_unknown' in earlier:
            return f'I may already have started {label}. Look at {match[0]} on the computer first.'
        self.draft = Draft(secrets.token_hex(8), 'new', target, label, message, len(earlier), time.monotonic() + 90, start=start)
        return self.draft.aloud()

    async def propose(self, to, message, previous):
        """Hold an instruction until the caller has heard it and agreed. Nothing is submitted."""
        if previous and previous.start and flat(to) in ('selected', 'unknown', 'none', 'new', flat(previous.label)):
            # It belongs to the session that is still to be started.
            return await self.plan(**previous.start, message=message)
        message = plain(message.replace('\u2019', "'"))
        if long := toolong(message, 1600):
            return long
        word = to.casefold().removeprefix('session ').strip()
        target = previous.target if previous and previous.target and not previous.start else self.target
        if word in ('selected', 'unknown', 'none'):
            word = 'selected' if target else 'unknown'
        rows, slot = await self.lookup(os.getenv('PHONE_DEFAULT_SESSION') if word == 'unknown' else None)
        check(self.live())
        reply = None
        if word == 'selected':
            slot = next((i for i, row in enumerate(rows, 1) if row and row['target'] == target), None)
        elif re.fullmatch(NUMBER, word):
            slot = number(word)
            if slot > len(rows) or rows[slot - 1] is None:
                slot, reply = None, f'Session {word} is not available. Which session should get it?'
        elif word != 'unknown':
            slot, reply = find(to, rows)
        row = rows[slot - 1] if slot else None
        earlier = self.ledger.earlier(self.thread, row['target'], message) if row else []
        if 'outcome_unknown' in earlier:
            return f'Session {slot} may already have that. ' + UNCERTAIN
        self.draft = Draft(secrets.token_hex(8), slot, row and row['target'], row and row['label'],
                           message, len(earlier), expires(message))
        return reply or self.draft.aloud()

    async def natural(self, action, slot, arg, read, words, fields=None):
        """Answer with (reply, None) or hand one agreed draft to the ordinary dispatch path."""
        draft, self.draft = self.draft, None
        self.dropped = False
        puzzled, self.puzzled = self.puzzled, 0
        if action == 'instruct' and dropping(arg['heard']):
            # Said before the readback began, it can look like the next message.
            action, slot, arg = 'cancel', None, arg['heard']
        if action == 'instruct' and agreed(arg['heard'])[0] and assent(arg['message']):
            # Said once more after it was sent, the word must not become a message. An agent could take it for a yes.
            action, slot, arg = 'confirm', None, arg['heard']
        if draft and time.monotonic() > draft.expires:
            draft = None
            if action in ('confirm', 'repeat', 'cancel'):
                return 'That draft expired and was not sent. Please say it again.', None
        if draft and draft.session is None and action in ('select', 'search', 'clarify', 'unsure'):
            # The question was which session. A name or number answers it, whatever the model made of it.
            word = re.sub(r'^session\s+', '', ' '.join(re.findall('[a-z0-9]+', str(slot or (fields or {}).get('heard', '')).casefold())))
            rows, _ = await self.lookup()
            if re.fullmatch(NUMBER, word) or len(named(word, rows)) == 1:
                action, arg = 'recipient', word
        if draft and draft.session and action in ('confirm', 'cancel'):
            # "No, session four" corrects the recipient. The new draft is always read back.
            other = redirected(arg)
            if other and re.fullmatch(NUMBER, other) and number(other) != draft.session:
                action, arg = 'recipient', str(number(other))
        said = arg if draft and draft.session and action in ('confirm', 'unsure') and not assent(arg) else ''
        if added(said):
            # "Yes, but do not push" with only the yes understood. Add the rest word for word.
            return await self.propose('selected', draft.plus(added(said)), draft), None
        if len(said.split()) > 2:
            # More than a yes. The next one must follow a full readback that says nothing changed.
            self.draft = draft._replace(key=secrets.token_hex(8), expires=expires(draft.message), unchanged=True)
            return self.draft.aloud(), None
        if action == 'unsure':
            action, arg = 'clarify', 'unclear'
        if action == 'hangup' and not leaving(arg):
            if not draft:
                return 'Say goodbye to end the call.', None
            action, arg = 'clarify', 'unclear'
        if action == 'hangup' and draft and draft.refused:
            # The host refused an agreed request. Keep its wording, never the agreement.
            self.unsent_at_goodbye = draft.unsent()
        if (draft and draft.start and action == 'new' and arg['message'] == draft.message and flat(arg['name']) != flat(draft.label)
                and flat(arg['name']) in [flat(r['label']) for r in self.rows if r] and not re.search(r'(?i)\b(?:call|name)', arg['heard'])):
            # "Let umbra do that instead" names a session that exists. The readback says who gets it.
            action, arg = 'recipient', arg['name']
        if action == 'recipient' and draft and draft.start:
            # A listed session gets the task instead, or the name is that of another group.
            rows, _ = await self.lookup()
            groups = [flat(g) for g in (await self.spots()).get('groups', [])]
            if flat(arg) in groups or not (re.fullmatch(NUMBER, arg.casefold().removeprefix('session ').strip()) or named(arg, rows)):
                return await self.plan(**dict(draft.start, group=arg), message=draft.message), None
        if action == 'recipient':
            return (await self.propose(arg, draft.message, draft) if draft
                    else 'Nothing is waiting to be sent.'), None
        if draft and draft.start and action == 'new' and assent(arg['heard']) and arg['message'] == draft.message:
            action, arg = 'confirm', arg['heard']
        if (draft and draft.session and action == 'instruct' and arg['message'] == draft.message and assent(arg['heard'])
                and arg['to'].casefold().removeprefix('session ') in ('selected', 'unknown', str(draft.session), draft.label.casefold())):
            action, arg = 'confirm', arg['heard']
        if action == 'new':
            reply, new = await self.plan(**{k: arg[k] for k in ('agent', 'group', 'name', 'message')}), self.draft
        if action == 'instruct':
            to, message = arg['to'], arg['message']
            if draft and draft.session and to.casefold().strip() == 'unknown':
                # Nobody else was named, so it belongs to the waiting draft.
                to = 'selected'
                if draft.message.rstrip('.?!').casefold() not in message.casefold():
                    message = draft.plus(message)
            reply, new = await self.propose(to, message, draft), self.draft
        if action in ('instruct', 'new'):
            if draft and new and new.target and (new.target, new.message) == (draft.target, draft.message):
                self.draft = new._replace(unchanged=True)
                reply = self.draft.aloud()
            return reply, None
        if action == 'cancel':
            return (f"Dropped. Nothing was {'started' if draft.start else 'sent'}." if draft else 'Nothing is waiting.'), None
        if action in ('confirm', 'repeat', 'clarify') and draft:
            self.draft = draft._replace(expires=expires(draft.message), early=False)
            if action == 'clarify' and arg == 'two_agents':
                return REASONS[arg], None
            if action == 'clarify':
                heard = draft.session and read == draft.key
                return (draft.confirm() if heard else self.draft.aloud()), None
            yes = action == 'confirm' and approves(arg, draft.session)
            if action == 'confirm' and draft.session and not yes and read == draft.key:
                return draft.confirm(), None
            if yes and draft.session and read == draft.key and not (
                    type(words) is str and approves(words, draft.session)):
                # The second listen, which never saw the draft, did not hear the same agreement.
                return 'I did not clearly hear affirmative. ' + draft.confirm(), None
            # Agreement counts only for the draft that was read out completely and exactly.
            if not yes or draft.session is None or read != draft.key:
                self.draft = self.draft._replace(early=yes)
                return self.draft.aloud(), None
            self.draft = None
            return None, draft
        if action in ('confirm', 'repeat'):
            return 'Nothing is waiting to be sent.', None
        if action == 'clarify':
            self.puzzled = puzzled + 1 if arg == 'unclear' else 0
            if self.puzzled > 1:
                return HELP, None
            return REASONS[arg], None
        if draft and action in ('list', 'groups', 'group', 'search', 'page', 'current', 'answer', 'settings', 'speech'):
            # Looking something up keeps the wording. A new key makes a later agreement read it again.
            self.draft = draft._replace(key=secrets.token_hex(8))
        self.dropped = draft is not None and self.draft is None
        return None, None

    async def launch(self, item, draft):
        """Start the session the caller agreed to, once."""
        request = self.request('start', item, **draft.start, message=draft.message)
        if not self.ledger.claim(self.thread, dict(request, target=draft.target), draft.sent):
            return 'Duplicate or locked. Nothing was started.'
        self.delivery = 'outcome_unknown'
        group, row = draft.start['group'], None
        unsure = f'I do not know whether {draft.label} was started. Look at {group} on the computer. Do not try again before that.'
        self.leaving(draft.about(), draft.message, unsure)
        try:
            reply = await self.channel.request(request, self.live)
            state = reply['state']
            if state == 'refused':
                self.ledger.release(request['operation'])
                self.sent.pop()
                self.delivery, self.outcome = None, False
                # Keep the plan. A later yes counts only after this new readback.
                self.draft = draft._replace(key=secrets.token_hex(8), expires=expires(draft.message), unchanged=False, refused=True)
                return self.draft.aloud()
            if state != 'outcome_unknown':
                check(re.fullmatch('[a-f0-9]{64}', reply['target']))
                row = dict(target=reply['target'], provider=draft.start['agent'], label=draft.label, groups=[group])
            self.ledger.finish(request['operation'], state)
            self.delivery = state
        except Exception:
            state, row = 'outcome_unknown', None
        if row is None:
            return unsure
        self.sent[-1]['status'] = status(state)
        self.started[row['target']] = row
        self.catalog = self.ledger.slots(self.thread, [row])
        self.rows += [None] * (len(self.catalog) - 1 - len(self.rows)) + [row]
        self.follow(len(self.catalog), row, sent=True)
        self.ledger.select(self.thread, row['target'])
        self.target = row['target']
        if not self.preferences.speech.updates:
            return f'Started {draft.label} in {group}. Automatic updates are off.'
        return f'Started {draft.label} in {group}. I can reach it in a minute or two, and will read its messages as they arrive.'

    def leaving(self, to, message, unsure):
        """Note a message as possibly sent before it leaves. If everything stops now, the next call must not say it was not sent."""
        self.sent.append(dict(to=to, message=message, status=unsure))
        self.memory.save(self)

    async def respond(self, item, text, own=None, **how):
        self.quoting, self.question = None, False
        reply = await self.act(item, text, **how)
        self.answered = True
        if how.get('natural'):
            try:
                heard = json.loads(how['tool']['arguments'])['heard']
            except (ValueError, KeyError, TypeError):
                heard = ''
            self.record(('phone', own), ('caller', heard), ('phone', None if self.question else self.quoting or reply))
        return reply

    def record(self, *lines):
        """Keep the course of the call as the model sees it, where an agent's message is only a reference."""
        self.story = [*self.story, *([time.time(), f'{who}: {text[:240]}'] for who, text in lines if text)][-16:]
        self.memory.save(self)

    async def dispatch(self, request, agreement):
        """One claim and one operation. Only a proven pre-admission refusal may retry."""
        # A local command adapter only supports a single request.
        peer = self.channel.writer if agreement else None
        reply = await self.channel.request(request, self.live)
        for delay in (*RETRY_DELAYS, None):
            if reply.get('state') != 'refused':
                break
            reason = reply.get('reason', '')
            if not isinstance(reason, str) or not (BROKER_CODE.fullmatch(reason) or reason == 'PLAN_CHANGED'):
                reason = 'UNSPECIFIED'
            self.refusals.append(reason)
            plan = reply.get('retryPlan')
            if (peer is None or reason != PRESSURE or delay is None
                    or not isinstance(plan, str) or not HEX.fullmatch(plan)
                    or plan != request.get('retryPlan', plan)):
                break
            # The relay prepares the same operation again and compares the broker's
            # plan hash (including turn, enrollment and text) before a fresh commit.
            def eligible():
                return (self.live() and peer is self.channel.writer
                        and time.monotonic() < agreement.expires)

            if not eligible():
                break
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                # No operation is in flight during backoff. Preserve only the
                # unsent wording if the handset disconnected during this wait.
                self.ledger.release(request['operation'])
                self.sent.pop()
                self.delivery = None
                self.unsent_at_goodbye = agreement.unsent()
                raise
            if not eligible():
                break
            request = dict(request, retryPlan=plan)
            reply = await self.channel.request(request, eligible)
        return reply

    async def act(self, item, text, *, tool=None, direct=False, words=None, turn=None,
                  natural=False, read=None):
        check(self.live() and not self.busy and re.fullmatch('[a-zA-Z0-9_-]{1,128}', item))
        check(item not in self.seen and len(self.seen) < 600)
        self.seen.add(item)
        self.busy = True
        self.refusals = []
        focused = self.focus is not None and self.focus == self.target
        self.focus = None
        agreement, claimed = None, False
        self.outcome = False
        try:
            if direct or natural:
                check(tool is not None and text is None)
                check(type(turn) is int and self.last_turn < turn <= 600)
                focused = focused and turn == self.last_turn + 1
                self.last_turn = turn
            if tool is None:
                action, slot, arg = command(text)
            else:
                check(type(tool) is dict and set(tool) == {'name', 'arguments'})
                fields = None
                try:
                    action, slot, arg = decode(tool['name'], tool['arguments'], natural)
                    fields = json.loads(tool['arguments'])
                except (ValueError, KeyError, TypeError):
                    if not natural:
                        raise
                    # The model broke its own format. Nothing was understood.
                    action, slot, arg = 'clarify', None, 'unclear'
                if natural:
                    reply, agreement = await self.natural(action, slot, arg, read, words, fields)
                    if reply is not None:
                        return reply
                    if agreement:
                        self.outcome = True
                        if agreement.start:
                            return await self.launch(item, agreement)
                        action, slot, arg = 'send', agreement.session, agreement.message
                    elif action == 'answer' and slot is None and self.target is None and self.draft and type(self.draft.session) is int:
                        # Nobody was named yet but the one whose message waits, so the question is about its work.
                        slot = self.draft.session
                elif direct:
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
            if action == 'speech':
                return self.preferences.customize(**arg)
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
                lines, offset, size = self.page
                shift = {'previous page': -size, 'repeat page': 0}.get(arg, size)
                if not 0 <= offset + shift < len(lines):
                    return 'No more pages in that direction.'
                return self.present(lines, offset + shift, size)
            # A list is read in one go unless the caller chose other settings.
            whole = 16 if natural and self.preferences.current == Profile() else None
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
                names = ([f"{w['label']}{' in ' + w['groups'][0] if w['groups'] else ''} "
                          + (' and '.join(dict(STATES)[s] for s in doing(w['states'])) or 'has an unknown state') + '.' for w in rows]
                         if whole else self.preferences.current.windows(rows))
                if natural and not names and filters:
                    return (f"No window is {' or '.join(sorted(filters))}. "
                            f"I can see {several(len(result['windows']), 'window')}.")
                return self.present(names or ['No matching windows.'], size=whole)
            if natural and action == 'read' and arg == 'rest' and not self.rest:
                return 'There is nothing more to read.'
            if natural and slot is None and self.target is None and not os.getenv('PHONE_DEFAULT_SESSION'):
                # "What do you need from me" at the start of a call, or "what is the result" about no session.
                if action == 'read' and arg == 'last':
                    action, arg = 'overview', 'all'
                elif action == 'read' and arg != 'rest':
                    return 'Which session should I read?'
            # At the start of a call nothing is known yet, so any question needs that look.
            if action == 'answer' and (slot is None and self.target is None and not self.answered
                                       or type(slot) is str and (slot == 'all' or self.crowd(slot))):
                # A question about several sessions. Look first, then answer it in the phone's own words.
                await self.overview(item, None)
                self.quoting, self.question = None, True
                return ''
            if action == 'overview':
                everything = flat(arg) in ('all', 'everything', 'everyone', 'allsessions', 'allgroups')
                reply = await self.overview(item, None if everything else arg)
                if reply is not None:
                    return reply
                # "How is garden going" can also mean the session with that name.
                action, slot, arg = 'read', arg, 'last'
            default = None
            if natural and action == 'read' and arg != 'rest' and slot is None and self.target is None:
                default = os.getenv('PHONE_DEFAULT_SESSION')
            rows, fallback = await self.lookup(default)
            check(self.live())
            if default:
                if fallback is None:
                    return 'Which session should I read?'
                slot = fallback
            if type(slot) is str:
                slot, question = find(slot, rows)
                if slot is None:
                    return question.replace('Which number should get it?', 'Say list sessions to hear the names.').replace(
                        'Which number?', 'Ask again with the number.')
            if natural and action in ('groups', 'group', 'search', 'answer'):
                rows = await self.placed(rows, item)
                if action in ('groups', 'group'):
                    await self.regroup()
                check(self.live())
            if action == 'answer':
                # The voice answers from the scene. Look first at what the session wrote by now.
                if slot is not None:
                    check(0 < slot <= len(rows) and rows[slot - 1])
                    row = rows[slot - 1]
                    try:
                        reply = await self.channel.request(self.request('read', item, target=row['target'], index=1), self.live)
                        found = reply if reply['state'] == 'reply' else None
                    except Exception:
                        # What is known already may still answer it.
                        found = None
                    check(self.live())
                    if found or row['label'] not in [n['from'] for n in self.notes]:
                        self.note(row['label'], found)
                    watched = self.watches.get(row['target'])
                    if found and watched:
                        watched.update(new=watched['new'] or watched['seen'] not in (None, mark(found['text'])), seen=mark(found['text']))
                    self.ledger.select(self.thread, row['target'])
                    self.target = row['target']
                self.question = True
                return ''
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
                if natural:
                    # A group can be there without an agent in it.
                    counts = dict({group: 0 for group in self.groups or []}, **counts)
                order = sorted(counts, key=str.casefold)
                if natural:
                    # The list ends with a group, so that "the last two" are two groups for everyone.
                    lines = [' '.join([several(len(order), 'group') + '.'] * bool(order) + [ungrouped(rows)]).strip()]
                    lines = [text for text in lines if text]
                    lines += [f"{g}, {several(counts[g], 'session') if counts[g] else 'no sessions'}." for g in order]
                else:
                    lines = [f'{g}, {counts[g]}' for g in order]
                return self.present(lines or ['No verified groups.'], size=whole)
            if action in ('list', 'group', 'search'):
                lines = []
                found = named(arg, rows) if natural and action == 'search' else []
                for i, row in enumerate(rows, 1):
                    if row is None:
                        continue
                    if natural and action == 'search':
                        matches = i in found
                    elif natural and action == 'group':
                        matches = any(flat(group) == flat(arg) for group in row['groups'])
                    elif action == 'search':
                        matches = any(arg.casefold() in field.casefold()
                                      for field in [row['label'], *row['groups']])
                    else:
                        matches = action == 'list' or any(
                            group.casefold() == arg.casefold() for group in row['groups'])
                    if matches:
                        name = f"{row['provider']} {row['label']}"
                        groups = ' in ' + ', '.join(row['groups']) if row['groups'] else ''
                        selected = ' selected' if row['target'] == self.target else ''
                        if whole and action == 'list':
                            lines.append(f"{i}, {row['label']}{',' + selected if selected else ''}.")
                        elif self.preferences.current.detail == 'names':
                            lines.append(f"Session {i} {row['label']}{selected}")
                        else:
                            lines.append(f'Session {i} {name}{groups}{selected}')
                if natural and not lines and action == 'search':
                    return f'I found no session called {arg}. Say list sessions to hear the names.'
                if natural and not lines and action == 'group':
                    known = next((group for group in self.groups or [] if flat(group) == flat(arg)), None)
                    return f'{known} has no sessions.' if known else f'I see no agents in {arg}.' if not self.groups else (
                        f'I see no group called {arg}. There is {listed(self.groups)}.')
                if whole and action == 'list' and lines:
                    lines.insert(0, several(len(lines), 'session') + '.')
                return self.present(lines or ['No matching sessions.' if action != 'list'
                                              else 'No enrolled sessions available.'], size=whole)
            if natural and action == 'read' and arg == 'rest':
                # Go on with what the caller just heard, even if another session is selected.
                row, text, clipped = self.rest
                if slot is not None and (not 0 < slot <= len(rows) or (rows[slot - 1] or {}).get('target') != row['target']):
                    return 'There is nothing more to read from that session.'
                self.rest = None
                self.quoting = f"{row['label']} continues: [the rest of its message]"
                text += ' The end is missing. It is too long for the phone.' if clipped else ''
                return f"{row['label']} continues: {text}"
            if slot is not None:
                check(0 < slot <= len(rows))
                row = rows[slot - 1]
            else:
                row = next((r for r in rows if r and r['target'] == self.target), None)
            check(row is not None)
            check(not natural or action != 'send' or (agreement and row['target'] == agreement.target))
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
            watched = self.watches.get(row['target']) if natural else None
            if natural and action == 'read' and arg == 'next':
                if not self.preferences.speech.updates:
                    return 'Automatic updates are off. Say resume automatic updates first.'
                self.follow(rows.index(row) + 1, row)
                self.ledger.select(self.thread, row['target'])
                self.target = row['target']
                return f"Okay. I will read new messages from {row['label']} as they arrive."
            request = self.request(action, item, target=row['target'])
            if action == 'send':
                request['message'] = arg
                if not self.ledger.claim(self.thread, request, agreement.sent if agreement else 0):
                    return 'Duplicate or locked. No new instruction submitted.'
                claimed = True
                self.delivery = 'outcome_unknown'
                self.leaving(row['label'], arg, UNCERTAIN)
            elif action == 'read':
                request['index'] = (2 if arg == 'previous' else 1) if natural else arg
            try:
                reply = (await self.dispatch(request, agreement) if action == 'send'
                         else await self.channel.request(request, self.live))
                state = reply['state']
                if action == 'send' and state == 'refused':
                    self.ledger.release(request['operation'])
                    self.sent.pop()
                    self.delivery = None
                    if not agreement:
                        return refusal(self.refusals[-1]) + ' Please try again shortly.'
                    # Keep the wording. A later yes counts only after this new readback.
                    self.outcome = False
                    self.draft = agreement._replace(key=secrets.token_hex(8), expires=expires(agreement.message),
                                                    unchanged=False, refused=True, reason=self.refusals[-1])
                    return self.draft.aloud()
                check(self.live())
                if action == 'send':
                    self.ledger.finish(request['operation'], state)
                    self.delivery = state
                    self.sent[-1]['status'] = status(state)
                    if state == 'outcome_unknown':
                        return UNCERTAIN
                elif action == 'read':
                    if state == 'unavailable':
                        # The host says the same for an empty history and a session that did not respond.
                        if not natural:
                            return 'Selection or reply unavailable.'
                        return (f"I see no recent message from {row['label']}. It may still be working, "
                                'or it is not answering. Try again in two minutes.')
                    check(state == 'reply')
                else:
                    check(state == 'selected')
            except Exception:
                if action == 'read':
                    return f"{row['label']} is not answering right now. Try again in two minutes."
                if natural and action != 'send':
                    return f"I could not reach {row['label']}."
                return UNCERTAIN if action == 'send' else 'Selection or reply unavailable.'
            self.ledger.select(self.thread, row['target'])
            self.target = row['target']
            if action == 'select':
                self.focus = self.target
            if natural and action == 'read':
                self.note(row['label'], reply, arg == 'previous')
                if watched and arg != 'previous':
                    if watched['seen'] not in (None, mark(reply['text'])):
                        watched['new'] = True
                    watched['seen'] = mark(reply['text'])
                    if arg == 'last' and self.preferences.speech.updates and not watched['new']:
                        if len(reply['text'].split()) <= 15:
                            # It may have answered with the same words again.
                            self.rest = None
                            self.quoting = f"{row['label']} still says: [its last message]"
                            return f"{row['label']} still says: {spoken(reply['text'])}"
                        return f"No new message from {row['label']} yet. I will read it when it arrives."
                return self.tell(row, reply, arg)
            if action == 'read':
                self.quoting = 'Reply.'
                return ('Clipped reply. ' if reply['clipped'] else 'Reply. ') + reply['text']
            if action == 'send' and natural:
                self.follow(slot, row, sent=True)
                if not self.preferences.speech.updates:
                    return f"Sent to {row['label']}. Automatic updates are off."
                return f"Sent to {row['label']}. I will read its messages as they arrive."
            if action == 'send':
                return receipt(state)
            return 'Selected ' + row['label']
        except Exception:
            if agreement:
                return UNCERTAIN if claimed else 'That session is no longer available. Nothing was sent.'
            return 'Session unavailable. Ask for the current list.'
        finally:
            self.busy = False
