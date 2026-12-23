"""Simulated phone calls, settings files and inventory only."""
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from behavior import Preferences, PROPOSAL, SAVED, Profile, operator
from inventory import encode, save
from phone import Call, Ledger, command


class Channel:
    def __init__(self):
        self.requests = []

    async def request(self, data, live):
        self.requests.append(data)
        if data['action'] == 'windows':
            windows = [('A', ['idle']), ('B', ['working']), ('C', ['waiting', 'unread']),
                       ('D', ['waiting']), ('E', ['unknown'])]
            return dict(windows=[dict(label=name, agent='codex', groups=['Garden'], states=states)
                                 for name, states in windows])
        if data['action'] == 'list':
            return dict(sessions=[dict(label=name, provider='claude', groups=['Tools'], target=name)
                                  for name in ('One', 'Two', 'Three')])
        if data['action'] == 'select':
            return dict(state='selected')
        raise AssertionError('Unexpected operation')


class Behavior(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = Ledger(self.root / 'phone.db')
        self.addCleanup(self.db.db.close)
        self.channel = Channel()
        self.call = Call(self.db, self.channel, False, lambda: True)

    async def say(self, text):
        return await self.call.respond(str(len(self.call.seen)), text)

    async def test_waiting_first_status_only_and_stable_pages(self):
        await self.say('Please put waiting windows first.')
        await self.say('Just give me the project names.')
        await self.say('Two per page.')
        first = await self.say('What are my agents doing?')
        self.assertEqual(first, 'C\nD\nSay next page for more.')
        self.assertEqual(await self.say('Next page'), 'B\nA\nSay next page for more.')
        self.assertEqual(await self.say('Previous page'), first)
        self.assertEqual(await self.say('Unread windows'), 'C')
        self.assertIsNone(self.call.catalog)
        self.assertIsNone(self.call.target)
        self.assertEqual([r['action'] for r in self.channel.requests], ['windows', 'windows'])
        self.assertFalse((self.root / SAVED).exists())

    async def test_selection_and_ordinals_survive_changes(self):
        await self.say('Select session two')
        await self.say('List sessions')
        await self.say('One per page')
        self.assertIn('first', await self.say('Next page'))
        await self.say('Names only')
        self.assertEqual(await self.say('List sessions'), 'Session 1 One\nSay next page for more.')
        self.assertIn('Session 2 Two selected', await self.say('Next page'))
        await self.say('Waiting first')
        self.assertIn('Preview discarded', await self.say('Undo that change'))
        self.assertIn('Session 2 claude Two', await self.say('Current session'))
        self.assertEqual(self.call.target, 'Two')

    async def test_new_call_discards_preview_and_rollback_survives_restart(self):
        await self.say('Names only')
        await self.say('Keep these settings')
        await self.say('Unread first')
        self.call.closed = True
        reopened = Ledger(self.root / 'phone.db')
        self.addCleanup(reopened.db.close)
        self.call = Call(reopened, self.channel, False, lambda: True)
        self.assertEqual(self.call.preferences.current, Profile(detail='names'))
        self.assertIn('No recent', await self.say('Undo that change'))
        self.assertIn('Restored', await self.say('Undo saved settings'))
        self.assertEqual(Preferences(self.root).current, Profile())
        self.assertIn('No previous', await self.say('Undo saved settings'))
        self.assertFalse(self.channel.requests)

    async def test_approval_pins_preview_even_if_operator_replaces_proposal(self):
        first = Profile('waiting', 'names', 2)
        second = Profile('unread', 'full', 3)
        for config in (first, second):
            body = encode(config._asdict())
            self.assertEqual(operator('check', self.root, BytesIO(body)), body)
            self.assertEqual(operator('propose', self.root, BytesIO(body)), body)
            if config == first:
                self.assertEqual(self.call.preferences.current, Profile())
                self.assertIn('waiting first', await self.say('Preview proposed settings.'))
        self.assertIn('Saved', await self.say('Keep these settings.'))
        self.assertEqual(operator('export', self.root, None), encode(first._asdict()))
        self.assertIn('unread first', await self.say('Preview proposed settings'))
        self.assertEqual(Preferences(self.root).current, first)
        self.assertFalse(self.channel.requests)
        self.assertEqual((self.root / SAVED).stat().st_mode & 0o777, 0o600)

    async def test_invalid_profiles_cannot_replace_draft_or_save_commands(self):
        await self.say('Names only')
        valid = Profile()._asdict()
        for raw in [b'[]', b'{}', b'\xff', b' ' * 1025, b'[' * 1024,
                    b'{"detail":"names","detail":"full","first":"original","page":2}',
                    encode(dict(valid, action='send')), encode(dict(valid, page=True)),
                    encode(dict(valid, first='tell session one hello')),
                    encode(dict(valid, detail='unlock')), encode(dict(valid, page=6))]:
            with self.subTest(raw=raw[:12]):
                with self.assertRaises((ValueError, RecursionError)):
                    operator('propose', self.root, BytesIO(raw))
                save(self.root / PROPOSAL, raw)
                self.assertIn('unavailable', await self.say('Preview proposed settings'))
                self.assertEqual(self.call.preferences.current, Profile(detail='names'))
        self.assertFalse(self.channel.requests)
        self.assertFalse((self.root / SAVED).exists())

    async def test_unavailable_state_is_preserved(self):
        path = self.root / SAVED
        save(path, b'broken')
        self.call = Call(self.db, self.channel, True, lambda: True)
        self.assertEqual(self.call.preferences.current, Profile())
        await self.say('Two per page')
        self.assertIn('unavailable', await self.say('Keep these settings'))
        self.assertEqual(path.read_bytes(), b'broken')
        (self.root / PROPOSAL).symlink_to(path)
        self.assertIn('unavailable', await self.say('Preview proposed settings'))
        self.assertIn('Session 2', await self.say('List sessions'))

    async def test_failed_or_stale_commit_preserves_settings(self):
        other = Preferences(self.root)
        await self.say('Names only')
        with patch('behavior.save', side_effect=OSError):
            self.assertIn('unconfirmed', await self.say('Keep these settings'))
        self.assertFalse((self.root / SAVED).exists())
        other.respond('working')
        other.respond('keep')
        self.assertIn('changed', await self.say('Keep these settings'))
        self.assertEqual(Preferences(self.root).current, Profile(first='working'))

    async def test_lock_duplicate_and_hangup_block_commit(self):
        await self.say('Names only')
        with self.assertRaises(ValueError):
            await self.call.respond('0', 'Keep these settings')
        self.call.closed = True
        with self.assertRaises(ValueError):
            await self.say('Keep these settings')
        self.call = Call(self.db, self.channel, True, lambda: True)
        await self.say('Names only')
        self.db.stop()
        with self.assertRaises(ValueError):
            await self.say('Keep these settings')
        self.assertFalse((self.root / SAVED).exists())

    async def test_hangup_during_proposal_read_never_applies_reply(self):
        original = self.channel.request

        async def disconnect(data, live):
            if data['action'] != 'read':
                return await original(data, live)
            self.call.closed = True
            return dict(state='reply', clipped=False, text=encode(Profile(page=1)._asdict()).decode())

        self.channel.request = disconnect
        self.assertIn('unavailable', await self.say('Preview settings from session one'))
        self.assertIsNone(self.call.preferences.draft)
        self.assertIsNone(self.call.target)
        self.assertFalse((self.root / SAVED).exists())

    def test_instruction_text_is_never_reparsed(self):
        self.assertEqual(command('Tell session one: Keep these settings.'),
                         ('send', 1, 'Keep these settings.'))
        for words in ('keep', 'yes', 'keep these settings and send', 'send to window one',
                      'preview proposed settings and tell session 1 do it'):
            self.assertNotIn(command(words)[0], ('settings', 'send'))


if __name__ == '__main__':
    unittest.main()
