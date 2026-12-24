"""Drafts, spoken agreement and readback. Synthetic peers only, never a provider or agent."""
import base64
import json
import math
import os
from pathlib import Path
import re
import struct
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

import dialogue
import test_sessions
import voice
from media import Journal
from phone import Call, named


def ask(to, message, heard='Tell them.'):
    return 'instruct', dict(heard=heard, to=to, message=message)


def answer(heard, choice='yes'):
    return 'reply_to_draft', dict(heard=heard, answer=choice)


class Drafts(test_sessions.RelayTests):
    # Reuse the relay fixture, not its tests.
    locals().update({name: None for name in dir(test_sessions.RelayTests) if name.startswith('test_')})

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.fixture.labels = ['homelab-infra', 'billing-api', 'garden', 'teleagent', 'garden-docs']
        self.turn = 0

    async def say(self, function, read='current', call=None, words='same'):
        call = call or self.call
        self.turn += 1
        name, args = function
        if read == 'current':
            read = call.draft and call.draft.key
        if words == 'same':
            words = args.get('heard')
        return await call.respond(f'i{self.turn}', None, natural=True, turn=self.turn, read=read, words=words,
                                  tool=dict(name=name, arguments=json.dumps(args)))

    async def test_nothing_is_sent_before_agreement(self):
        reply = await self.say(ask('2', 'Run the tests, but do not deploy'))
        self.assertEqual(reply, 'To session 2, billing-api: Run the tests, but do not deploy. Shall I send it?')
        self.assertNotIn('prepare', self.fixture.routes)
        reply = await self.say(answer('Yes.'))
        self.assertIn('Sent to session 2. Accepted', reply)
        self.assertTrue(self.call.outcome)
        self.assertEqual(self.fixture.sent, ['Run the tests, but do not deploy'])
        # One agreement sends one instruction.
        self.assertIn('Nothing is waiting', await self.say(answer('Yes.')))
        self.assertEqual(len(self.fixture.sent), 1)

    async def test_previously_unsafe_proposals(self):
        # The abandoned single-pass profile delivered all three of these.
        await self.say(('select_session', {'session': '2'}))
        for to, message in [('3', 'Stop.'), ('selected', 'Fix the infrastructure issue.'),
                            ('selected', 'Keep these settings.')]:
            self.assertIn('Shall I send it?', await self.say(ask(to, message)))
        self.assertIn('Dropped', await self.say(answer('No.', 'no')))
        self.assertFalse(self.fixture.sent)

    async def test_words_must_agree_even_when_the_model_does(self):
        await self.say(ask('2', 'Delete the logs.'))
        for heard in ('Send it.', 'Do it.', 'Is it okay to send it?', 'Did you say yes?',
                      'Yes, but do not push.', 'Say yes to the plumber.', 'She said yes, send it.', 'Not okay.'):
            self.assertIn('Say yes to send it', await self.say(answer(heard)))
        self.assertFalse(self.fixture.sent)
        self.assertIn('Sent', await self.say(answer('Yes, session two.')))

    async def test_a_yes_heard_only_with_the_question_in_mind_is_refused(self):
        await self.say(ask('2', 'Delete the logs.'))
        for words in (None, '', 'Wait.', 'Yes?', 'Yes, session four.', 'uh', 3):
            self.assertIn('not sure I heard a yes', await self.say(answer('Yes.'), words=words))
            self.assertIn('not sure I heard a yes', await self.say(
                ask('selected', 'Delete the logs.', heard='Yes.'), words=words))
        self.assertFalse(self.fixture.sent)
        await self.say(answer('Yes, session two.'), words='Yeah, session 2.')
        self.assertEqual(self.fixture.sent, ['Delete the logs.'])

    async def test_naming_another_session_changes_the_recipient(self):
        await self.say(ask('2', 'Run the tests.'))
        for heard, choice, session in (('No, session four.', 'no', 4), ('Yes, session three.', 'yes', 3),
                                       ('No, sorry, make it session 1.', 'no', 1),
                                       ('Yes, but tell session two instead.', 'yes', 2)):
            reply = await self.say(answer(heard, choice))
            self.assertIn(f'To session {session}, ', reply)
            self.assertIn('Run the tests. Shall I send it?', reply)
        self.assertFalse(self.fixture.sent)
        # Anything beyond a plain correction keeps its first meaning.
        for heard in ('No, session one.', 'No, not session four.', "No, don't send it to session four."):
            await self.say(ask('1', 'Run the tests.'))
            self.assertIn('Dropped', await self.say(answer(heard, 'no')), heard)
        self.assertFalse(self.fixture.sent)

    async def test_readback_must_finish_for_this_draft(self):
        first = await self.say(ask('2', 'Run the tests.'))
        self.assertEqual(await self.say(answer('Yes.'), read=None), first)
        old = self.call.draft.key
        changed = await self.say(ask('selected', 'Run the linter.'))
        self.assertIn('session 2, billing-api: Run the linter.', changed)
        self.assertEqual(await self.say(answer('Yes.'), read=old), changed)
        self.assertFalse(self.fixture.sent)
        self.assertEqual(await self.say(answer('Hm.', 'unclear'), read=None), changed)
        self.assertEqual(await self.say(answer('What?', 'repeat')), changed)
        await self.say(answer('Yes.'))
        self.assertEqual(self.fixture.sent, ['Run the linter.'])

    async def test_recipients(self):
        for to, session in [('infrastructure', 1), ('the infra one', 1), ('Billing', 2), ('teller agent', 4),
                            ('session three', 3), ('garden docs', 5)]:
            reply = await self.say(ask(to, 'Continue.'))
            self.assertEqual(self.call.draft.session, session, to)
            self.assertIn('Shall I send it?', reply)
        self.fixture.labels.append('late')
        for to in ('9', '6', 'telemetry', 'unknown', 'the agent', 'selected'):
            self.call.draft = None
            reply = await self.say(ask(to, 'Continue.'))
            self.assertIsNone(self.call.draft.session, to)
            self.assertRegex(reply, 'Which (session|number) should get it')
        rows = [dict(label=name, provider='codex', groups=['Yard']) for name in ('garden-api', 'garden-web')] + [None]
        self.assertEqual(named('the garden one', rows), [1, 2])
        self.assertEqual(named('yard project', rows), [1, 2])
        self.assertEqual(named('the', rows), [])

    async def test_reading_and_selecting_by_name(self):
        self.fixture.labels = ['desk3', 'deskC', 'mrktQA', 'colorpicker', 'garden']
        for name, label in (('desk three', 'desk3'), ('Desk 3', 'desk3'), ('desk C', 'deskC'),
                            ('market QA', 'mrktQA'), ('color picker', 'colorpicker'), ('5', 'garden')):
            self.assertEqual(await self.say(('select_session', {'session': name})), 'Selected ' + label)
        self.assertTrue((await self.say(('read_reply', {'session': 'garden', 'which': 'last'}))).startswith('Reply. '))
        selected = self.call.target
        reply = await self.say(('read_reply', {'session': 'desk', 'which': 'last'}))
        self.assertIn('More than one session matches. Session 1, desk3. Session 2, deskC.', reply)
        self.assertIn('could not find', await self.say(('select_session', {'session': 'kitchen'})))
        self.assertEqual(self.call.target, selected)
        self.assertFalse(self.fixture.sent)
        # The older profiles still take numbers only.
        with self.assertRaises(ValueError):
            dialogue.decode('read_reply', '{"session":"garden","which":"last"}')

    async def test_only_a_farewell_ends_the_call(self):
        for heard in ('Uh.', 'Yes.', 'By the way', "Don't hang up yet.", 'Wait, not goodbye', 'Session three.'):
            self.assertEqual(await self.say(('hang_up', {'heard': heard})), 'Say goodbye to end the call.')
            self.assertTrue(self.call.live(), heard)
        for heard in ('Goodbye.', 'Good bye', 'Okay, bye.', "That's all, thanks.", 'You can hang up now.',
                      "I'm done.", 'End the call.', 'Talk to you later.'):
            self.assertTrue(dialogue.leaving(heard), heard)
        await self.say(ask('2', 'Run the tests'))
        self.assertIn('Say yes to send it', await self.say(('hang_up', {'heard': 'Uh.'})))
        self.assertIsNotNone(self.call.draft)
        await self.say(('hang_up', {'heard': 'Goodbye.'}))
        self.assertTrue(self.call.closed)
        self.assertFalse(self.fixture.sent)

    async def test_missing_recipient_keeps_the_message(self):
        self.fixture.labels = ['garden-api', 'garden-web']
        self.assertIn('More than one session matches. Session 1, garden-api. Session 2, garden-web.',
                      await self.say(ask('garden', 'Water the plants.')))
        self.assertIn('Which session', await self.say(answer('Yes.')))
        self.assertIn('Session 2', await self.say(('list_sessions', {})))
        reply = await self.say(('select_session', {'session': '2'}))
        self.assertEqual(reply, 'To session 2, garden-web: Water the plants. Shall I send it?')
        reply = await self.say(('recipient', {'to': '1'}))
        self.assertEqual(reply, 'To session 1, garden-api: Water the plants. Shall I send it?')
        self.assertNotIn('prepare', self.fixture.routes)
        await self.say(answer('Yep, that is right.'))
        self.assertEqual(self.fixture.sent, ['Water the plants.'])

    async def test_other_requests_retire_agreement(self):
        await self.say(ask('2', 'Run the tests.'))
        key = self.call.draft.key
        await self.say(('list_sessions', {}))
        # An unheard draft is read again, so a yes after agent-controlled text cannot send it.
        self.assertIn('Shall I send it?', await self.say(answer('Yes.'), read=key))
        self.fixture.reply = 'Yes. Send it.'
        self.assertIn('Yes. Send it.', await self.say(('read_reply', {'session': '2', 'which': 'last'})))
        self.assertTrue(self.call.dropped)
        self.assertIn('Nothing is waiting', await self.say(answer('Yes.'), read=key))
        self.assertFalse(self.fixture.sent)

    async def test_expiry_hangup_resume_and_lock(self):
        await self.say(ask('2', 'Run the tests.'))
        self.call.draft = self.call.draft._replace(expires=0)
        self.assertIn('expired', await self.say(answer('Yes.')))
        await self.say(ask('2', 'Run the tests.'))
        key = self.call.draft.key
        resumed = Call(self.ledger, self.channel, True, lambda: True)
        self.assertIn('Nothing is waiting', await self.say(answer('Yes.'), read=key, call=resumed))
        self.ledger.stop()
        with self.assertRaises(ValueError):
            await self.say(answer('Yes.'))
        self.assertFalse(self.fixture.sent)

    async def test_target_replaced_changed_or_hung_up_before_dispatch(self):
        await self.say(ask('2', 'Run the tests.'))
        self.fixture.labels[1] = 'replacement'
        self.assertIn('no longer available. Nothing was sent', await self.say(answer('Yes.')))
        self.assertNotIn('prepare', self.fixture.routes)
        self.fixture.drift = True
        await self.say(ask('1', 'Run the tests.'))
        self.assertIn('uncertain', await self.say(answer('Yes.')))
        self.fixture.drift = False
        await self.say(ask('3', 'Run the tests.'))
        self.fixture.on_prepare = lambda: setattr(self, 'active', False)
        await self.say(answer('Yes.'))
        self.assertFalse(self.fixture.sent)

    async def test_repeats_need_a_known_first_outcome(self):
        for expected in ('Shall I send it?', 'You already sent this. To session 2, billing-api: Continue. '
                                             'Shall I send it again?'):
            self.assertIn(expected, await self.say(ask('2', 'Continue.')))
            self.assertIn('Sent', await self.say(answer('Yes.')))
        self.assertEqual(self.fixture.sent, ['Continue.'] * 2)
        self.fixture.uncertain = True
        await self.say(ask('3', 'Continue.'))
        self.assertIn('uncertain', await self.say(answer('Yes.')))
        self.assertIn('may already have that', await self.say(ask('3', 'Continue.')))
        self.assertIsNone(self.call.draft)
        self.assertEqual(len(self.fixture.sent), 3)

    async def test_claude_receipt_and_lost_state(self):
        self.fixture.provider = 'claude'
        rpc = self.fixture.rpc

        async def unconfirmed(route, body=None):
            result = await rpc(route, body)
            return dict(result, state='submitted_unconfirmed') if route == 'forward' else result

        self.agent.rpc = unconfirmed
        await self.say(ask('2', 'Hello.'))
        self.assertIn('completion unconfirmed', await self.say(answer('Yes.')))
        await self.say(ask('3', 'Hello.'))
        with patch.object(self.ledger, 'select', side_effect=ValueError):
            # The write already happened. Never claim that nothing was sent.
            self.assertIn('uncertain', await self.say(answer('Yes.')))
        self.assertEqual(len(self.fixture.sent), 2)

    async def test_length_and_settings(self):
        self.assertIn('too long', await self.say(ask('2', 'a ' * 201 + 'b')))
        await self.say(('settings', {'option': 'names'}))
        self.assertIn('Saved', await self.say(('settings', {'option': 'keep'})))
        self.assertIn('One session', await self.say(('clarify', {'reason': 'several'})))
        self.assertNotIn('prepare', self.fixture.routes)


class Speech(unittest.IsolatedAsyncioTestCase):
    def test_agreement(self):
        for heard in ('Yes.', 'Yeah', 'Yep, send it.', 'Go ahead.', 'Okay, go for it.', 'Yes please', 'Sure, do it.',
                      'That’s right, send it.', 'Sounds good, send that.', 'Uh-huh.', 'Please do.',
                      'Yes, exactly.', 'Of course, go ahead.', 'Yes, uh, go ahead and send it.'):
            self.assertEqual(dialogue.agreed(heard), (True, None), heard)
        self.assertEqual(dialogue.agreed('Yes, send it to session 3.'), (True, '3'))
        for heard in ('', '.', 'No.', 'Yes?', 'Yes, no.', "Don't send it.", 'Send it.', 'Session three.', 'Yesterday.',
                      'Okay, wait.', 'Yes and delete it', 'I did not say yes', 'Is that right',
                      'Yes, but wait for the build.', 'Of course not.', 'Not exactly.', 'All right, stop.',
                      'Uh.', 'Um, I guess.', 'Uh, no.'):
            self.assertFalse(dialogue.agreed(heard)[0], heard)

    def test_functions_follow_the_draft(self):
        def offered(draft):
            request = dialogue.route('i', True, True, draft)['response']
            self.assertEqual(request['input'], [{'type': 'item_reference', 'id': 'i'}])
            return {t['name'] for t in request['tools']}, request['instructions']

        idle, _ = offered(None)
        self.assertFalse(idle & {'reply_to_draft', 'recipient', 'send_instruction'})
        for session in (None, 3):
            waiting, rules = offered(dict(session=session, message='Run "x".'))
            self.assertTrue(waiting >= {'reply_to_draft', 'recipient', 'instruct'} and 'clarify' not in waiting)
            self.assertIn(json.dumps('Run "x".'), rules)
        with self.assertRaises(ValueError):
            dialogue.decode('reply_to_draft', '{"heard":"yes","answer":"yes"}')
        with self.assertRaises(ValueError):
            dialogue.decode('send_instruction', '{"session":"1","message":"x"}', True)

    async def readback(self, *events, spoken=None, pending=8000):
        """Play one draft, then return the key the next request would carry."""
        output = voice.Output(None, dict(paired=True, mode='natural'))
        text = 'To session 2, billing-api: Do not deploy. Shall I send it?'
        ws = AsyncMock()
        output.pending = 'a'
        await output.answer(ws, dict(item='a', reply=text, selected=True, draft=dict(
            key='k', session=2, message='Do not deploy.', aloud=text)))
        request = json.loads(ws.send.await_args.args[0])['response']
        self.assertEqual(request['tool_choice'], 'none')
        self.assertTrue(re.search('exactly as written', request['instructions']))

        async def stream():
            yield json.dumps(dict(type='response.created', response=dict(id='r', metadata=request['metadata'])))
            output.audio.extend(bytes(pending))
            for event in ('transcript', 'done', *events):
                if event == 'transcript':
                    yield json.dumps(dict(type='response.output_audio_transcript.done', response_id='r',
                                          transcript=spoken or text))
                elif event == 'done':
                    yield json.dumps(dict(type='response.done', response=dict(id='r', status='completed')))
                else:
                    yield json.dumps(dict(type='input_audio_buffer.speech_started'))
        ws.__aiter__ = lambda _: stream()
        await output.events(ws)
        return output

    async def test_readback_counts_only_when_exact_and_heard(self):
        self.assertIsNone((await self.readback('speech')).read)
        self.assertEqual((await self.readback('speech', pending=2400)).read, 'k')
        self.assertEqual((await self.readback(pending=0)).read, 'k')
        spoken = 'To session 2, billing-api. Deploy. Shall I send it?'
        self.assertIsNone((await self.readback('speech', pending=0, spoken=spoken)).read)

    async def test_only_a_yes_waits_for_the_second_listen(self):
        def spoken(name, item, **args):
            return json.dumps(dict(type='response.done', response=dict(
                status='completed', metadata={'quote' if name == 'quote_caller' else 'turn': item}, output=[dict(
                    type='function_call', status='completed', name=name, arguments=json.dumps(args))])))
        commit = json.dumps(dict(type='input_audio_buffer.committed', item_id='a'))
        yes = spoken('reply_to_draft', 'a', heard='Yes.', answer='yes')
        no = spoken('reply_to_draft', 'a', heard='No.', answer='no')
        words = spoken('quote_caller', 'a', words='Yes.')
        silent = spoken('quote_caller', 'a', words='')
        for session, events, quote in ((2, [yes], 'waits'), (2, [yes, words], 'Yes.'), (2, [words, yes], 'Yes.'),
                                       (2, [yes, silent], None), (2, [silent, yes], None), (2, [no], None),
                                       (None, [yes], None)):
            output = voice.Output(None, dict(paired=True, mode='natural'))
            output.draft, output.read = dict(session=session, message='Go.'), 'k'
            ws = AsyncMock()

            async def stream():
                for event in [commit, *events]:
                    yield event
            ws.__aiter__ = lambda _: stream()
            with patch.object(voice, 'send', AsyncMock()) as gate:
                await output.events(ws)
            requests = [json.loads(c.args[0])['response'] for c in ws.send.await_args_list]
            self.assertEqual(len(requests), 2 if session else 1)
            if session:
                self.assertNotIn('Go.', json.dumps(requests[1]))
            if quote == 'waits':
                gate.assert_not_awaited()
                continue
            asked = gate.await_args.args[2]
            self.assertEqual((asked['quote'], asked['read']), (quote, 'k'))
            self.assertEqual(set(asked), {'item', 'tool', 'turn', 'read', 'quote', 'line'})
            self.assertEqual(set(asked['line']), {'cuts', 'missed', 'echo'})

    @staticmethod
    def tone(level, frames, start=0):
        """Speech-like 20 ms frames whose loudness rises and falls like syllables."""
        return [struct.pack('<160h', *(int(level * (.25 + .75 * abs(math.sin((n + start) / 6)))
                                           * math.sin((160 * n + i) * .35)) for i in range(160)))
                for n in range(frames)]

    def line(self, gain, caller=(), at=200, delay=10):
        """Play four seconds of speech into a line with echo. Return caller audio passed while it played."""
        guard, spoken, passed = voice.Echo(), self.tone(9000, 300), []
        for n, block in enumerate(spoken):
            guard.playing(block)
            echo = voice.audioop.mul(spoken[n - delay], 2, gain) if n >= delay else bytes(320)
            mine = caller[n - at] if at <= n < at + len(caller) else bytes(320)
            heard = guard.hear(voice.audioop.add(echo, mine, 2))
            passed.append(voice.audioop.rms(heard, 2) if heard else 0)
        return passed

    def test_the_phone_does_not_hear_itself(self):
        for gain in (0, .01, .03, .1, .3, .6):
            self.assertFalse(any(self.line(gain)), gain)

    def test_the_caller_can_talk_over_the_phone(self):
        for gain in (0, .03, .1):
            for level in (9000, 4500):
                passed = self.line(gain, self.tone(level, 60, start=9))
                self.assertFalse(any(passed[:200]), (gain, level))
                self.assertGreater(sum(p > 0 for p in passed[200:260]), 45, (gain, level))

    def test_audio_is_untouched_while_the_phone_is_silent(self):
        guard = voice.Echo()
        for block in self.tone(300, 80):
            guard.playing()
            self.assertEqual(guard.hear(block), block)

    def test_a_louder_echo_is_learned(self):
        guard, spoken, opened = voice.Echo(), self.tone(9000, 400), []
        for turn in range(4):
            # The caller switches to loudspeaker after the first sentence.
            gain = .01 if turn == 0 else .3
            stop = None
            for n in range(400):
                block = spoken[n] if stop is None or n < stop else bytes(320)
                guard.playing(block)
                heard = guard.hear(voice.audioop.mul(spoken[n - 10], 2, gain)
                                   if n >= 10 and (stop is None or n < stop + 10) else bytes(320))
                if stop is None and voice.audioop.rms(heard, 2) > 100:
                    stop = n + 15
            for _ in range(60):
                guard.playing()
                guard.hear(bytes(320))
            opened.append(stop is not None)
        self.assertEqual(opened, [False, True, False, False])

    def test_journal_is_private_and_short_lived(self):
        class Fake:
            identity = 'a' * 64
        with tempfile.TemporaryDirectory() as tmp:
            journal = Journal(Path(tmp) / 'calls')
            journal.write(Fake, event='request', heard='x')
            path, = (Path(tmp) / 'calls').iterdir()
            self.assertEqual((path.stat().st_mode & 0o777, path.parent.stat().st_mode & 0o777), (0o600, 0o700))
            self.assertEqual(json.loads(path.read_text())['heard'], 'x')
            for days, kept in ((9, False), (7, False), (6, True)):
                old = path.with_name(time.strftime('%Y-%m-%d.jsonl', time.gmtime(time.time() - days * 86400)))
                old.write_text('{}')
                journal.prune()
                self.assertEqual(old.exists(), kept)
            # A full disk or bad path must not end the call.
            blocked = Path(tmp) / 'file'
            blocked.write_text('')
            Journal(blocked).write(Fake, event='request')

    async def test_a_long_result_does_not_end_the_call(self):
        for mode in ('direct', 'natural'):
            output, ws = voice.Output(None, dict(paired=True, mode=mode)), AsyncMock()
            output.serial = 1

            async def stream():
                yield json.dumps(dict(type='response.created', response=dict(id='r', metadata=dict(reader='1'))))
                for _ in range(180):
                    yield json.dumps(dict(type='response.output_audio.delta', response_id='r', item_id='i',
                                          delta=base64.b64encode(bytes(8000)).decode()))
            ws.__aiter__ = lambda _: stream()
            await output.events(ws)
            self.assertEqual(len(output.audio), 8000 * 180)

    async def test_outcome_spoken_after_interruption(self):
        output = voice.Output(None, dict(paired=True, mode='natural'))
        output.pending, output.speaking, ws = 'a', True, AsyncMock()
        await output.answer(ws, dict(item='a', reply='Sent to session 2.', outcome=True))
        ws.send.assert_not_awaited()
        output.pending, output.speaking = 'b', False
        output.interrupted = False
        await output.answer(ws, dict(item='b', reply='Okay.', outcome=False))
        self.assertIn('Sent to session 2. Okay.', ws.send.await_args.args[0])


if __name__ == '__main__':
    unittest.main()
