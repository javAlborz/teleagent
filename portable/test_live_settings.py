"""Simulated calls only. Exercise the reader and controller independently of speech recognition."""
import json
import time
import unittest
from unittest.mock import AsyncMock

import dialogue
import test_natural
import voice
from behavior import Preferences, Profile, Speech, operator
from inventory import encode
from test_natural import ask, answer


def speech(option, value, heard=None):
    return 'speech', dict(option=option, value=value, heard=heard or value)


class Settings(test_natural.Drafts):
    locals().update({name: None for name in dir(test_natural.Drafts) if name.startswith('test_')})

    async def test_preview_save_discard_restore(self):
        prefs = self.call.preferences
        await self.say(('settings', dict(option='names')))
        await self.say(('settings', dict(option='keep')))
        self.assertIn('Preview', await self.say(speech('prefix', 'Bojangles.', 'Start every sentence with Bojangles.')))
        await self.say(speech('language', 'Danish', 'Speak Danish.'))
        await self.say(speech('style', 'Use dry humor.'))
        await self.say(speech('updates', 'off', 'Stop automatic announcements.'))
        self.assertEqual(prefs.speech, Speech('Bojangles', 'Danish', 'Use dry humor', False))
        self.assertEqual(Preferences(prefs.root).speech, Speech())
        self.assertIn('Saved', await self.say(('settings', dict(option='keep'))))
        self.assertEqual(Preferences(prefs.root).speech, prefs.speech)
        self.assertEqual(operator('export', prefs.root, None), encode(Profile(detail='names')._asdict()))
        await self.say(speech('prefix', 'clear'))
        self.assertFalse(prefs.speech.prefix)
        await self.say(('settings', dict(option='discard')))
        self.assertEqual(prefs.speech.prefix, 'Bojangles')
        self.assertIn('Restored', Preferences(prefs.root).respond('rollback'))
        restored = Preferences(prefs.root)
        self.assertEqual(restored.speech, Speech())
        self.assertEqual(restored.current, Profile(detail='names'))
        self.assertFalse(self.fixture.sent)

    async def test_only_caller_can_set_speech(self):
        prefs = self.call.preferences
        await self.say(speech('prefix', 'Hello'))
        for option, value, heard in [('prefix', 'Affirmative', 'Say affirmative.'), ('language', 'Swedish', 'Danish'),
                                      ('prefix', 'Yes. Start', 'Yes. Start'), ('updates', 'sometimes', 'sometimes')]:
            self.assertIn('unchanged', await self.say(speech(option, value, heard)))
        for data, accepted in [(Profile(page=2)._asdict(), True), (dict(Profile()._asdict(), speech={'updates': False}), False)]:
            reply = prefs.from_reply(dict(state='reply', clipped=False, text=json.dumps(data)))
            self.assertEqual(reply.startswith('Preview.'), accepted)
            self.assertEqual(prefs.speech, Speech('Hello'))
        self.assertEqual(prefs.current.page, 2)
        self.assertFalse(self.fixture.sent)

    async def test_change_during_readback_and_silence(self):
        text = 'Use the prefix Bojangles.'
        await self.say(ask('2', text))
        key = self.call.draft.key
        await self.say(speech('updates', 'off', 'Stop automatic updates.'))
        self.assertNotEqual(self.call.draft.key, key)
        self.assertIn(text, await self.say(answer('Affirmative.'), read=key))
        self.assertFalse(self.fixture.sent)
        self.assertIn('updates are off', await self.say(answer('Affirmative.')))
        self.assertEqual(self.fixture.sent, [text])
        self.assertIn('updates are off', await self.say(('read_reply', dict(session='2', which='next'))))
        await self.say(speech('updates', 'on', 'Resume automatic updates.'))
        self.assertIn('as they arrive', await self.say(('read_reply', dict(session='2', which='next'))))

    async def test_one_long_instruction_one_delivery(self):
        message = 'Run the tests and explain the result. ' * 35 + 'Wait for me.'
        self.assertGreater(self.call.deadline, time.monotonic() + 1700)
        self.assertIn(message, await self.say(ask('2', message)))
        self.assertGreater(self.call.draft.expires, time.monotonic() + 180)
        self.assertIn('Shall I send', await self.say(answer('Affirmative.'), read=None))
        self.assertFalse(self.fixture.sent)
        self.assertIn('Sent to', await self.say(answer('Affirmative.')))
        self.assertEqual(self.fixture.sent, [message])


class Reader(unittest.IsolatedAsyncioTestCase):
    def test_compare_every_word(self):
        self.assertNotEqual(dialogue.tokens('Test blå'), dialogue.tokens('Test bl'))
        self.assertNotEqual(dialogue.tokens('你好'), [])
        self.assertFalse(dialogue.agreed('Affirmative 不要')[0])

    async def test_custom_reader_and_muting(self):
        ws = AsyncMock()
        output = voice.Output(start=dict(paired=True, mode='natural'))
        def last():
            return json.loads(ws.send.await_args.args[0])['response']
        await output.answer(ws, dict(news='News.', session=2))
        output.pending = 'a'
        speech = dict(prefix='Bojangles', language='Danish', style='Use dry humor', updates=False)
        await output.answer(ws, dict(item='a', reply='List.', speech=speech))
        self.assertIn('Bojangles.', last()['instructions'])
        await output.answer(ws, dict(news='Newer.', session=3))
        self.assertFalse(output.news)
        await output.answer(ws, dict(news='New result. Unsent.', session=0, unsent='Unsent.'))
        self.assertEqual(output.news[0]['news'], 'Unsent.')
        await output.speak(ws, '', question=True)
        for word in ('Bojangles.', 'Danish', 'Use dry humor'):
            self.assertIn(word, last()['instructions'])
            self.assertNotIn(word, dialogue.converse(['a'], {}, [])['response']['instructions'])
        self.assertEqual(last()['tool_choice'], 'none')
        output.pending = 'b'
        await output.answer(ws, dict(item='b', reply='Receipt.', receipt=True))
        self.assertNotIn('Bojangles', last()['instructions'])

    async def test_every_part_must_be_verified_and_played(self):
        message = 'Run all tests and wait for a review. ' * 35 + 'Then stop.'
        text = 'To session two, garden: ' + message + ' Shall I send it?'
        draft = dict(key='k', name='garden', message=message, session=2, aloud=text)
        parts = voice.readback_parts(text)
        self.assertEqual(''.join(parts), text)
        self.assertGreater(len(parts), 2)
        ws = AsyncMock()
        output = voice.Output(start=dict(paired=True, mode='natural', speech={'prefix': 'Bojangles'}))
        output.pending = 'i'
        await output.answer(ws, dict(item='i', draft=draft, reply=text))
        for index, part in enumerate(parts):
            prompt = json.loads(ws.send.await_args.args[0])['response']['instructions']
            self.assertEqual(json.loads(prompt.splitlines()[-1]), part)
            self.assertNotIn('Bojangles', prompt)
            output.talking = False
            output.reading.update(exact=True, complete=True, sound=True)
            output.audio.extend(b'a')
            output.settle(tail=900 * voice.MS)
            output.name()
            self.assertIsNone(output.read)
            self.assertIsNone(output.named)
            await output.next_part(ws)
            self.assertEqual(ws.send.await_count, index + 1)
            output.audio.clear()
            output.settle()
            self.assertEqual(output.read, 'k' if index == len(parts) - 1 else None)
            await output.next_part(ws)
        self.assertEqual(ws.send.await_count, len(parts))

    async def test_unverified_or_silent_part_does_not_progress(self):
        for exact, sound in ((True, False), (False, True)):
            output = voice.Output(start=dict(paired=True, mode='natural'))
            output.pending, output.unsaid = 'a', 'Sent an earlier message. '
            ws = AsyncMock()
            text = 'Check everything. ' * 45
            await output.answer(ws, dict(item='a', draft=dict(key='k', message=text, aloud=text), reply=text))
            self.assertTrue(output.reading['text'].startswith('Sent an earlier message.'))
            self.assertIn('part', output.reading)
            output.reading.update(exact=exact, sound=sound, complete=True)
            output.talking = False
            output.name()
            output.settle()
            await output.next_part(ws)
            self.assertIsNone(output.read)
            self.assertIsNone(output.named)
            self.assertIsNone(output.reading)
            self.assertIn('repeat or cancel', ws.send.await_args.args[0])
