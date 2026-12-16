"""The full set of data allowed across the bridge, with no free text."""
import json
import os
from pathlib import Path
import re
import tempfile
import time

TTL = 35
MAX_ROWS = 128
LIMIT = 32768


def check(ok):
    if not ok:
        raise ValueError('invalid portable data')


def validate(rows):
    check(type(rows) is list and len(rows) <= MAX_ROWS)
    seen = set()
    for row in rows:
        check(type(row) is dict and set(row) == {'id', 'provider', 'source', 'state', 'unread'})
        check(row['source'] in ('native', 'window'))
        check(row['provider'] in ('codex', 'claude'))
        check(row['state'] in ('idle', 'working', 'waiting', 'unknown'))
        check(type(row['unread']) is bool)
        check(re.fullmatch('[a-f0-9]{12}', row['id']) and row['id'] not in seen)
        seen.add(row['id'])
    return rows


def encode(value):
    return json.dumps(value, separators=(',', ':'), sort_keys=True).encode()


def save(path, data, mode=0o600):
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        try:
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), mode)
            os.fsync(out.fileno())
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def snapshot(path=Path('/inventory/current')):
    with path.open('rb') as stream:
        raw = stream.read(LIMIT + 1)
    check(len(raw) <= LIMIT)
    obj = json.loads(raw)
    check(set(obj) == {'time', 'rows'} and 0 <= time.time() - obj['time'] <= TTL)
    return validate(obj['rows'])


def report(rows):
    # Independent numbering avoids treating a tmux pane as a native identity.
    out = []
    for source in ('native', 'window'):
        subset = sorted((r for r in validate(rows) if r['source'] == source),
                        key=lambda r: (r['provider'], r['id']))
        for number, row in enumerate(subset, 1):
            out.append(f"{row['provider']} {source} {number} {row['state']}"
                       + (' unread' if row['unread'] else ''))
    return '\n'.join(out) or 'No matching agents or windows.'
