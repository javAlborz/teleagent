"""Presentation settings only. No prompts, addresses, target IDs or executable values."""
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import NamedTuple

from inventory import check, encode, save

LIMIT = 1024
SAVED = 'presentation.json'
PROPOSAL = 'presentation-proposal.json'
PRIORITIES = ('waiting', 'working', 'unread')


class Profile(NamedTuple):
    first: str = 'original'
    detail: str = 'full'
    page: int = 5

    def summary(self):
        order = 'original order' if self.first == 'original' else self.first + ' first'
        detail = 'names only' if self.detail == 'names' else 'full details'
        return f'{order}, {detail}, {self.page} per page.'

    def windows(self, rows):
        if self.first != 'original':
            order = [self.first] + [s for s in PRIORITIES if s != self.first]
            rows = sorted(rows, key=lambda row: next(
                (i for i, state in enumerate(order) if state in row['states']), len(order)))
        if self.detail == 'names':
            return [w['label'] for w in rows]
        return [f"{', '.join(w['groups'])} {w['label']} {w['agent']} {', '.join(w['states'])}"
                for w in rows]


def profile(obj):
    check(type(obj) is dict and set(obj) == set(Profile._fields))
    check(obj['first'] in ('original', *PRIORITIES) and obj['detail'] in ('names', 'full'))
    check(type(obj['page']) is int and 1 <= obj['page'] <= 5)
    return Profile(**obj)


def unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs))
    return result


def decode(raw):
    check(0 < len(raw) <= LIMIT)
    return json.loads(raw.decode('ascii'), object_pairs_hook=unique)


def read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        check(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
              and info.st_nlink == 1 and not info.st_mode & 0o077)
        return decode(stream.read(LIMIT + 1))


def saved(root):
    try:
        record = read(root / SAVED)
    except FileNotFoundError:
        return 0, Profile(), None
    check(type(record) is dict and set(record) == {'revision', 'active', 'previous'})
    revision = record['revision']
    check(type(revision) is int and 1 <= revision < 2**63)
    previous = record['previous']
    return revision, profile(record['active']), None if previous is None else profile(previous)


def change(words):
    """Match whole utterances only. Never reinterpret a command's payload."""
    text = words.lower().rstrip('.?!')
    choices = {
        'phone settings': 'show', 'what are my phone settings': 'show',
        'keep these settings': 'keep', 'save these settings': 'keep',
        'discard preview': 'discard', 'undo that change': 'undo',
        'undo saved settings': 'rollback', 'preview default settings': 'reset',
        'preview proposed settings': 'proposal', 'preview settings': 'help',
        'just the names': 'names', 'names only': 'names',
        'just give me the project names': 'names', 'full details': 'full',
        'original window order': 'original',
    }
    text = text.removeprefix('please ').removeprefix('please, ')
    if text in choices:
        return choices[text]
    order = re.fullmatch(r'(?:(?:put|show|list) )?(waiting|working|unread)(?: windows)? first', text)
    if order:
        return order[1]
    count = re.fullmatch(r'(?:show )?([1-5]|one|two|three|four|five)(?: items)? per page', text)
    if count:
        token = count[1]
        return int(token) if token.isdigit() else 'zero one two three four five'.split().index(token)


ERRORS = (ValueError, TypeError, OSError, RecursionError)


class Preferences:
    """One private draft per call. Only the single active controller saves settings."""
    def __init__(self, root):
        self.root = root
        self.draft = None
        self.just_saved = False
        try:
            self.base = saved(root) if root is not None else None
        except ERRORS:
            self.base = None

    @property
    def current(self):
        return self.draft or (self.base[1] if self.base else Profile())

    def commit(self, active, previous):
        if not self.base or saved(self.root) != self.base:
            return 'Settings changed or unavailable. Check again on a new call.'
        revision = self.base[0] + 1
        check(revision < 2**63)
        record = dict(revision=revision, active=active._asdict(),
                      previous=previous._asdict() if previous else None)
        save(self.root / SAVED, encode(record))
        self.base = revision, active, previous
        self.draft = None
        self.just_saved = previous is not None
        return ('Saved. ' if self.just_saved else 'Restored. ') + active.summary()

    def respond(self, option):
        if option == 'help':
            return ('Try waiting windows first, names only, or three per page. '
                    'Say keep these settings or discard preview.')
        if option == 'show':
            scope = 'Preview' if self.draft else 'Saved' if self.base and self.base[0] else 'Default'
            return scope + '. ' + self.current.summary()
        if option in ('discard', 'undo') and self.draft:
            self.draft = None
            self.just_saved = False
            return 'Preview discarded. ' + self.current.summary()
        if option == 'discard':
            return 'No preview to discard.'
        try:
            if option == 'keep':
                if not self.draft:
                    return 'No preview to save.'
                if not self.base:
                    return 'Saved settings unavailable. Preview stays on this call.'
                if self.draft == self.base[1]:
                    self.draft = None
                    return 'Already using those settings.'
                return self.commit(self.draft, self.base[1])
            if option in ('undo', 'rollback'):
                if self.draft:
                    return 'Discard or save the preview first.'
                if option == 'undo' and not self.just_saved:
                    return 'No recent settings change. Say undo saved settings to restore the previous version.'
                if not self.base or not self.base[2]:
                    return 'No previous settings available.'
                return self.commit(self.base[2], None)
            if option == 'proposal':
                check(self.root is not None)
                candidate = profile(read(self.root / PROPOSAL))
            elif option == 'reset':
                candidate = Profile()
            elif option in ('names', 'full'):
                candidate = self.current._replace(detail=option)
            elif option in ('original', *PRIORITIES):
                candidate = self.current._replace(first=option)
            else:
                check(type(option) is int and 1 <= option <= 5)
                candidate = self.current._replace(page=option)
        except ERRORS:
            if option == 'proposal':
                return 'Proposal unavailable. Settings unchanged.'
            return 'Settings update unconfirmed. Check phone settings on a new call.'
        return self.preview(candidate)

    def preview(self, candidate):
        self.draft = candidate
        self.just_saved = False
        return 'Preview. ' + candidate.summary() + ' Say keep these settings or discard preview.'

    def from_reply(self, reply):
        # A reply is untrusted data. Do not speak it, search it for commands,
        # or pass it to the transcription parser, even when validation fails.
        try:
            check(type(reply) is dict and reply.get('state') == 'reply' and reply.get('clipped') is False)
            text = reply.get('text')
            check(type(text) is str and len(text) <= LIMIT)
            candidate = profile(decode(text.encode('ascii')))
        except ERRORS:
            return 'No complete settings profile in the latest reply. Settings unchanged.'
        return self.preview(candidate)


def operator(action, root, source):
    if action == 'export':
        return encode(saved(root)[1]._asdict())
    check(action in ('check', 'propose'))
    body = encode(profile(decode(source.read(LIMIT + 1)))._asdict())
    if action == 'propose':
        save(root / PROPOSAL, body)
    return body


if __name__ == '__main__':
    try:
        check(len(sys.argv) == 2)
        print(operator(sys.argv[1], Path('/state'), sys.stdin.buffer).decode('ascii'))
    except ERRORS:
        sys.exit('Presentation settings unavailable or invalid.')
