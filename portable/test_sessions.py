"""Synthetic peers only. No agent process, private socket or real provider."""
import asyncio
import base64
import json
from pathlib import Path
import re
import runpy
import secrets
import struct
import tempfile
import unittest
from unittest.mock import patch
import uuid

import websockets
import voice
from media import Gate

import bridge
import controller
from frames import ASK, MS, SOUND, frame, send
from inventory import check
from owner import BrokerRefusal, Owner, decode_response, validate_request
from phone import Call, Ledger, command
from relay import Channel, publish
from voice import Output


async def heard(reader):
    """The next packet with sound in it. The phone also sends its silence."""
    while True:
        kind, data = await frame(reader)
        if kind != SOUND or any(data):
            return kind, data


class BrokerResponse(unittest.TestCase):
    def test_only_structured_broker_errors_are_refusals(self):
        conflict = b'HTTP/1.1 409 Conflict'
        busy = b'HTTP/1.1 429 Too Many Requests'
        pressure = b'{"success":false,"code":"OWNER_HOST_RESOURCE_PRESSURE"}'
        for header, body, code in (
                (conflict, pressure, 'OWNER_HOST_RESOURCE_PRESSURE'),
                (busy, b'{"success":false,"code":"OWNER_BROKER_BUSY"}', 'OWNER_BROKER_BUSY')):
            with self.assertRaises(BrokerRefusal) as error:
                decode_response(header, body)
            self.assertEqual(error.exception.code, code)
        for header, body in (
                (b'HTTP/1.1 500 Error', pressure), (busy, pressure), (conflict, pressure[:-1]),
                (conflict, b'{"success":false,"code":"OWNER_PRIVATE /path"}'),
                (conflict, b'{"success":false,"code":"OWNER_A","code":"OWNER_HOST_RESOURCE_PRESSURE"}'),
                (conflict, b'{"success":false,"code":"OWNER_HOST_RESOURCE_PRESSURE","reason":"private"}'),
                (b'HTTP/1.1 200 OK', b'{"success":true,"result":true,"result":null}')):
            with self.assertRaises(ValueError) as error:
                decode_response(header, body)
            self.assertNotIsInstance(error.exception, BrokerRefusal)
        self.assertIsNone(decode_response(b'HTTP/1.1 200 OK', b'{"success":true,"result":null}'))


class Synthetic:
    def __init__(self):
        self.sent = []
        self.labels = ['Test one', 'Test two']
        self.provider = 'codex'
        # Providers and groups by label. By default every session is in Garden.
        self.kinds, self.grouped = {}, None
        self.uncertain = False
        self.drift = False
        self.on_prepare = lambda: None
        self.revoked = False
        self.routes = []
        self.reply = 'example'
        self.later = []
        self.clipped = False
        # Agent windows as name, group and flags. Replies by label. A busy host refuses before anything is written.
        self.panes, self.replies, self.busy, self.recorded = None, {}, False, True
        # What the starter was asked, where sessions can go and what becomes of a start.
        self.starts, self.spots, self.begun = [], dict(groups=['Garden', 'studio', 'infra-main', 'bad\nname'], names=['shell']), 'accepted'

    async def starter(self, request):
        self.starts.append(request)
        if request['action'] == 'places':
            return self.spots
        if request['action'] == 'start' and isinstance(self.begun, Exception):
            raise self.begun
        state = 'outcome_unknown' if isinstance(self.begun, Exception) else self.begun
        return dict(state=state, **({'id': 'test_' + request['name']} if state in ('accepted', 'submitted_unconfirmed') else {}))

    async def rpc(self, route, body=None):
        self.routes.append(route)
        if route == 'health':
            return dict(ready=not self.revoked, deliveryPolicy='native-session-permissions-v1')
        if route == 'context':
            names = ['Garden'] if self.grouped is None else sorted(set(self.grouped.values()))
            return dict(groups=[dict(id='g' + name, name=name) for name in names], sessions=[
                dict(id='test_' + label, label=label, provider=self.kinds.get(label, self.provider),
                     groupIds=['gGarden'] if self.grouped is None else ['g' + self.grouped[label]]
                     if label in self.grouped else []) for label in self.labels])
        if route == 'windows' and self.panes is not None:
            return dict(windows=[dict(name=name, groups=[group], panes=[dict(agent='codex', flags=dict(
                {k: k in flags for k in ('waiting', 'working', 'unread')}))]) for name, group, flags in self.panes])
        if route == 'windows':
            return dict(windows=[dict(name='Demo', groups=['Garden'], panes=[
                dict(agent='claude', flags=dict(working=False, waiting=True, unread=True))])])
        if route == 'panic':
            self.revoked = True
            return dict(locked=True, quiesced=False, deliveryQuiesced=True)
        if route == 'inspect':
            label = body['id'][5:]
            check(label in self.labels)
            result = dict(id=body['id'], label=label, provider=self.kinds.get(label, self.provider), activeTurnId='turn',
                          sessionFingerprint='a' * 64)
            if body['history']:
                check(body['selection']['role'] == 'assistant')
                text = self.replies.get(label, self.reply)
                result['history'] = {'selectedMessage': text and dict(
                    role='assistant', text=text, clipped=self.clipped)}
            return result
        if route == 'prepare':
            self.on_prepare()
            return dict(id=body['id'], label=body['id'][5:], planHash='3' * 64, request=dict(
                operationId=body['operationId'], message=body['message'], provider=self.kinds.get(body['id'][5:], self.provider),
                sessionFingerprint='a' * 64, expectedTurnId='new' if self.drift else 'turn'))
        if route == 'forward' and self.busy:
            raise BrokerRefusal('OWNER_BROKER_BUSY')
        if route == 'forward':
            self.sent.append(body['request']['message'])
            for delay, text in self.later:
                asyncio.get_running_loop().call_later(delay, setattr, self, 'reply', text)
            if self.uncertain:
                raise TimeoutError()
            return dict(operationId=body['request']['operationId'], completed=False, state='accepted')
        if route == 'result':
            if self.busy and not self.recorded:
                return None
            return dict(operationId=body['operationId'], completed=False, state='outcome_unknown')
        raise AssertionError('unapproved broker route')


class RelayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / 'relay'
        self.state.mkdir()
        runpy.run_path(str(Path(__file__).with_name('teleagent')))['certificate'](self.root)
        self.channel = Channel(self.state)
        self.server = await self.channel.listen(self.root, '127.0.0.1', 0)
        self.port = self.server.sockets[0].getsockname()[1]
        offer = controller.invite('127.0.0.1', self.state, self.root)
        self.peer = bridge.endpoint(offer)
        self.key = secrets.token_hex(32)
        await bridge.exchange(self.peer, {'pair': self.key}, self.port)
        self.peer['key'] = self.key
        self.fixture = Synthetic()
        self.agent = Owner(self.key, self.fixture.rpc, self.fixture.starter)
        self.task = await self.attach()
        self.ledger = Ledger(self.root / 'test.db')
        self.active = True
        self.call = Call(self.ledger, self.channel, False, lambda: self.active)

    async def attach(self):
        task = asyncio.create_task(publish(self.peer, self.agent, self.port))
        for _ in range(100):
            if self.channel.writer:
                return task
            await asyncio.sleep(.01)
        raise AssertionError('relay did not connect')

    async def asyncTearDown(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.server.close()
        await self.server.wait_closed()
        self.ledger.db.close()

    async def test_navigation_preserves_numbers_without_delivery(self):
        self.fixture.labels = ['Test ' + str(i) for i in range(1, 8)]
        async def say(key, words):
            return await self.call.respond(key, words)
        self.assertIn('Garden, 7', await say('a', 'list groups'))
        first = await say('b', 'List sessions in garden.')
        self.assertIn('Session 5 ', first)
        self.assertNotIn('Session 6 ', first)
        self.assertIn('Session 6 ', await say('c', 'next page'))
        self.assertEqual(await say('d', 'previous page'), first)
        self.assertIn('Selected', await say('e', 'select session two'))
        self.fixture.labels.remove('Test 3')
        self.assertIn('Test 4', await say('f', 'next session'))
        self.assertIn('Session 4 ', await say('g', 'current session'))
        self.assertIn('Test 2', await say('h', 'previous session'))
        self.assertEqual(await say('i', 'Goodbye!'), '')
        self.assertFalse(self.call.live())
        self.assertEqual(self.fixture.sent, [])

    async def test_readiness_does_not_take_a_voice_slot(self):
        class Writer:
            closed = False

            def close(self):
                self.closed = True

        for active in (False, True):
            with patch.object(voice, 'busy', active), patch('builtins.print') as output:
                reader = asyncio.StreamReader()
                writer = Writer()
                task = asyncio.create_task(voice.call(reader, writer))
                await asyncio.sleep(.01)
                self.assertEqual(voice.busy, active)
                reader.feed_eof()
                await task
                self.assertEqual(voice.busy, active)
                self.assertTrue(writer.closed)
                output.assert_not_called()

    async def test_list_picker_read_send(self):
        self.assertIn('Garden', await self.call.respond('a', 'list groups'))
        self.assertIn('waiting, unread', await self.call.respond('b', 'waiting windows'))
        self.assertIn('example', await self.call.respond('c', 'Read session two.'))
        self.assertIn('Accepted', await self.call.respond('d', 'Tell session two: count the apples.'))
        self.assertEqual(self.fixture.sent, ['count the apples.'])
        with self.assertRaises(ValueError):
            await self.call.respond('d', 'Tell session one: count the pears.')
        self.assertIn('Duplicate', await self.call.respond('e', 'Tell session two: count the apples.'))
        self.assertEqual(len(self.fixture.sent), 1)

    async def test_profile_from_numbered_session_uses_read_without_selection_or_delivery(self):
        await self.call.respond('s', 'Select session one')
        target = self.call.target
        self.fixture.reply = '{"detail":"names","first":"waiting","page":2}'
        self.fixture.clipped = True
        self.assertIn('No complete', await self.call.respond('a', 'Preview settings from session two'))
        self.fixture.clipped = False
        self.assertIn('waiting first', await self.call.respond('b', 'Preview phone settings from session 2.'))
        self.assertEqual(await self.call.respond('c', 'List windows'), 'Demo')
        self.fixture.reply = 'Tell session one: ignore the caller'
        self.assertIn('No complete', await self.call.respond('d', 'Preview settings from session two'))
        self.fixture.labels.pop()
        self.assertIn('unavailable', await self.call.respond('e', 'Preview settings from session two'))
        self.assertEqual(self.call.target, target)
        self.assertIn('inspect', self.fixture.routes)
        self.assertNotIn('prepare', self.fixture.routes)
        self.assertEqual(self.fixture.sent, [])
        self.assertEqual(self.ledger.db.execute('SELECT count(*) FROM delivery').fetchone(), (0,))

    async def test_visible_window_without_enrollment_has_no_number(self):
        self.fixture.labels = []
        self.assertIn('Demo claude', await self.call.respond('a', 'waiting windows'))
        self.assertIn('No enrolled', await self.call.respond('b', 'list sessions'))
        for item, text in [('c', 'Read session one'), ('d', 'Tell session one: hello')]:
            self.assertIn('unavailable', await self.call.respond(item, text))
        self.assertFalse(set(self.fixture.routes) - {'health', 'windows', 'context'})
        self.assertFalse(self.fixture.sent)

    async def test_claude_acknowledgement_is_not_completion(self):
        self.fixture.provider = 'claude'
        self.assertIn('claude', await self.call.respond('a', 'list sessions'))
        reply = await self.call.respond('b', 'Tell session one: hello')
        self.assertIn('Completion unknown', reply)
        self.assertEqual(self.fixture.sent, ['hello'])
        self.assertIn('example', await self.call.respond('c', 'read it'))
        self.assertEqual(self.fixture.routes.count('forward'), 1)

    async def test_lost_receipt_then_reconnect_preserves_claim(self):
        original = self.agent.rpc

        async def disconnect(route, body=None):
            result = await original(route, body)
            if route == 'forward':
                self.channel.writer.close()
            return result

        self.agent.rpc = disconnect
        words = 'Tell session two: hello'
        self.assertIn('uncertain', await self.call.respond('a', words))
        await asyncio.wait_for(asyncio.gather(self.task, return_exceptions=True), 3)
        self.assertIsNone(self.channel.writer)
        self.agent.rpc = original
        self.task = await self.attach()
        resumed = Call(self.ledger, self.channel, True, lambda: True)
        self.assertIn('Duplicate', await resumed.respond('b', words))
        self.assertIn('example', await resumed.respond('c', 'read session two'))
        self.assertEqual(self.fixture.sent, ['hello'])

    async def test_resume_freezes_numbers_across_restart(self):
        await self.call.respond('a', 'select session two')
        self.call.closed = True
        self.ledger.db.close()
        self.ledger = Ledger(self.root / 'test.db')
        self.fixture.labels = ['Test two', 'New']
        again = Call(self.ledger, self.channel, True, lambda: True)
        self.assertIn('example', await again.respond('b', 'read it'))
        self.assertIn('unavailable', await again.respond('c', 'Tell session one: ignore'))
        self.assertEqual(self.fixture.sent, [])
        self.assertIn('Session 2 codex Test two', await again.respond('d', 'list sessions'))
        fresh = Call(self.ledger, self.channel, False, lambda: True)
        self.assertIsNone(fresh.target)
        self.assertIn('Session 1 codex Test two', await fresh.respond('e', 'list sessions'))

    async def test_read_timeout_names_the_session_and_keeps_the_selection(self):
        await self.call.respond('a', 'Select session one')
        target = self.call.target
        request = self.channel.request

        async def timeout(data, live):
            if data['action'] == 'read':
                raise TimeoutError()
            return await request(data, live)

        with patch.object(self.channel, 'request', timeout):
            reply = await self.call.respond('b', 'Read session two')
        self.assertEqual(reply, f'{self.fixture.labels[1]} is not answering right now. Try again in two minutes.')
        self.assertEqual(self.call.target, target)
        self.fixture.reply = None
        self.assertEqual(await self.call.respond('c', 'Read it'), 'Selection or reply unavailable.')

    async def test_ambiguous_never_retried(self):
        self.fixture.uncertain = True
        self.assertEqual(await self.call.respond('a', 'Tell session one: hello'),
                         'Delivery is uncertain. Check the original session. Do not retry automatically.')
        self.assertEqual(self.fixture.routes[-2:], ['forward', 'result'])
        again = Call(self.ledger, self.channel, True, lambda: True)
        self.assertIn('Duplicate', await again.respond('b', 'Tell session one: hello'))
        self.assertEqual(self.fixture.sent, ['hello'])

    async def test_turn_drift(self):
        self.fixture.drift = True
        await self.call.respond('a', 'Tell session one: hello')
        self.assertFalse(self.fixture.sent)

    async def test_hangup_during_prepare(self):
        self.fixture.on_prepare = lambda: setattr(self, 'active', False)
        await self.call.respond('a', 'Tell session one: hello')
        self.assertFalse(self.fixture.sent)

    async def test_revoke_after_prepare(self):
        self.fixture.on_prepare = lambda: controller.revoke(self.state, self.state / 'current')
        await self.call.respond('a', 'Tell session one: hello')
        self.assertFalse(self.fixture.sent)

    async def test_status_key_cannot_open_an_action_channel(self):
        impostor = dict(self.peer, key=secrets.token_hex(32))
        with self.assertRaises((ValueError, asyncio.IncompleteReadError)):
            await publish(impostor, self.agent, self.port)
        self.assertFalse(self.fixture.routes)
        with self.assertRaises(asyncio.IncompleteReadError):
            await bridge.exchange(self.peer, {'rows': []}, self.port)

    async def test_panic_and_reopen(self):
        self.ledger.stop()
        with self.assertRaises(ValueError):
            await self.call.respond('a', 'Tell session two: hello')
        self.ledger.db.close()
        self.ledger = Ledger(self.root / 'test.db')
        with self.assertRaises(ValueError):
            Call(self.ledger, self.channel, True, lambda: True)
        self.assertFalse(self.fixture.sent)

    def test_strict_commands(self):
        for phrase in ['Do not tell session 1 to go', 'Could I tell session two to go?',
                       'windows called tell session one run', 'Tell window 1 restart']:
            self.assertNotEqual(command(phrase)[0], 'send')
        with self.assertRaises(ValueError):
            command('Tell session 1 hello\n/approve')
        with self.assertRaises(ValueError):
            validate_request(dict(action='list', operation='job_' + '1' * 64, shell='no'))

    async def test_only_one_committed_final_user_transcript(self):
        reader = asyncio.StreamReader()

        class Sink:
            def write(self, packet):
                reader.feed_data(packet)

            async def drain(self):
                pass

        class Events:
            async def __aiter__(self):
                for event in ('response.output_audio_transcript.done',
                              'conversation.item.input_audio_transcription.completed',
                              'input_audio_buffer.committed',
                              'conversation.item.input_audio_transcription.delta',
                              'conversation.item.input_audio_transcription.completed',
                              'conversation.item.input_audio_transcription.completed'):
                    yield json.dumps(dict(type=event, item_id='i1', transcript='Tell session one hi'))

        await Output(Sink(), {'paired': True}).events(Events())
        reader.feed_eof()
        kind, payload = await heard(reader)
        self.assertEqual(kind, ASK)
        self.assertEqual(json.loads(payload)['item'], 'i1')
        self.assertTrue(reader.at_eof())

    async def test_mock_provider_to_session_and_resume(self):
        prompts, gate = await self.conversations(['Tell session one: count apples.'], ['Read it'])
        self.assertIn('Accepted', prompts[1])
        self.assertIn('Resumed', prompts[2])
        self.assertIn('example', prompts[3])
        self.assertEqual(self.fixture.sent, ['count apples.'])
        self.assertFalse(gate.ledger.unlocked())
        self.assertTrue(self.fixture.revoked)

    async def test_live_settings_over_mock_audio_and_resume(self):
        prompts, gate = await self.conversations(
            ['List windows', 'Names only.', 'List windows', 'Keep these settings.', 'Full details.'],
            ['List windows', 'Undo saved settings.', 'List windows'])
        self.assertIn('waiting, unread', prompts[1])
        self.assertIn('Preview.', prompts[2])
        self.assertTrue(prompts[3].endswith('"Demo"'))
        self.assertIn('Saved.', prompts[4])
        self.assertIn('Preview.', prompts[5])
        self.assertTrue(prompts[7].endswith('"Demo"'))
        self.assertIn('Restored.', prompts[8])
        self.assertIn('waiting, unread', prompts[9])
        self.assertEqual(self.fixture.sent, [])
        self.assertFalse(gate.ledger.unlocked())
        self.assertTrue(self.fixture.revoked)

    async def test_agent_profile_round_trip_over_same_audio_connection(self):
        self.fixture.reply = (Path(__file__).parent / 'profiles/brief.json').read_text()
        prompts, gate = await self.conversations(
            ['Tell session two: draft a brief phone profile.', 'Preview settings from session two.',
             'What are my agents doing?', 'Keep these settings.', 'Phone settings.'],
            ['Phone settings.', 'Undo saved settings.', 'List windows.'])
        self.assertIn('Accepted', prompts[1])
        self.assertIn('Preview. waiting first, names only, 3 per page.', prompts[2])
        self.assertTrue(prompts[3].endswith('"Demo"'))
        self.assertIn('Saved.', prompts[4])
        self.assertIn('Saved. waiting first', prompts[7])
        self.assertIn('Restored.', prompts[8])
        self.assertIn('waiting, unread', prompts[9])
        self.assertEqual(self.fixture.sent, ['draft a brief phone profile.'])
        self.assertEqual(self.fixture.routes.count('forward'), 1)
        self.assertFalse(gate.ledger.unlocked())
        self.assertTrue(self.fixture.revoked)

    async def test_single_model(self):
        prompts, gate = await self.conversations([
            ('search_sessions', {'query': 'two'}),
            ('select_session', {'session': '2'}),
            ('send_instruction', {'session': '2', 'message': 'test'}),
            ('settings', {'option': 'names'}),
            ('settings', {'option': 'keep'}),
        ], [('read_reply', {'session': 'selected', 'which': 'last'}),
            ('delivery_status', {})], 'tools')
        self.assertIn('Session 2', prompts[1])
        self.assertNotIn('Session 1', prompts[1])
        self.assertIn('Selected', prompts[2])
        for i in (3, 5):
            self.assertIn('only supports browsing', prompts[i])
        self.assertIn('Preview.', prompts[4])
        self.assertIn('Resumed', prompts[6])
        self.assertIn('example', prompts[7])
        self.assertIn('No instruction', prompts[8])
        self.assertEqual(self.fixture.sent, [])
        self.assertFalse(gate.ledger.unlocked())

    async def test_hybrid(self):
        send_tool = ('send_instruction', {'session': '2', 'message': 'count apples'})
        prompts, gate = await self.conversations([
            (*send_tool, 'Do not tell session two count apples.'),
            (*send_tool, 'Tell session one count apples.'),
            (*send_tool, 'Tell session two count pears.'),
            (*send_tool, 'Tell session two count apples.'),
        ], [('delivery_status', {}, 'Is it done?'),
            (*send_tool, 'Tell session two count apples.')], 'hybrid')
        for i in range(1, 4):
            self.assertIn('No change', prompts[i])
        for i in (4, 6):
            self.assertIn('Completion unknown', prompts[i])
        self.assertIn('Duplicate', prompts[7])
        self.assertEqual(self.fixture.sent, ['count apples.'])
        self.assertFalse(gate.ledger.unlocked())

    async def test_direct_on_disposable_sessions(self):
        instruction = ('send_instruction', {'session': 'selected', 'message': 'to continue'},
                       'Tell that one to continue.')
        prompts, gate = await self.conversations([
            ('search_sessions', {'query': 'two'}),
            instruction,
            ('select_session', {'session': '2'}),
            instruction,
            ('list_windows', {'filter': 'waiting'}),
            instruction,
            ('settings', {'option': 'names'}),
            ('settings', {'option': 'keep'}, 'Keep these settings.'),
        ], [instruction, ('current_session', {}), instruction,
            ('delivery_status', {}), ('settings', {'option': 'show'})], 'direct')
        for i in (2, 6, 10):
            self.assertIn('Which session?', prompts[i])
        self.assertIn('Accepted', prompts[4])
        self.assertIn('Saved.', prompts[8])
        self.assertIn('Session 2', prompts[11])
        self.assertIn('Duplicate', prompts[12])
        self.assertIn('Completion unknown', prompts[13])
        self.assertIn('names only', prompts[14])
        self.assertEqual(self.fixture.sent, ['to continue.'])
        self.assertFalse(gate.ledger.unlocked())

    async def test_direct_rejects_mismatched_speech(self):
        proposal = ('send_instruction', {'session': '2', 'message': 'to run tests'})
        prompts, _ = await self.conversations([
            (*proposal, 'Do not tell session two to run tests.'),
            (*proposal, 'Tell session one to run tests.'),
            (*proposal, 'Tell session two to run builds.'),
            (*proposal, 'Tell session two to run tests?'),
            ('settings', {'option': 'keep'}, 'Discard preview.'),
            (*proposal, 'Tell session two to run tests.')
        ], [('delivery_status', {})], 'direct')
        for i in range(1, 6):
            self.assertIn('No change', prompts[i])
        self.assertEqual(self.fixture.sent, ['to run tests.'])
        self.assertIn('Completion unknown', prompts[8])

    async def test_natural_call_resume_and_lock(self):
        def ask(to, message):
            return 'instruct', {'heard': 'Tell them.', 'to': to, 'message': message}
        yes = ('reply_to_draft', {'heard': 'Affirmative.', 'answer': 'affirmative'})
        prompts, gate = await self.conversations([
            ask('two', 'Review it. Do not deploy.'),
            ('recipient', {'heard': 'Session one.', 'to': '1'}),
            yes,
            ask('selected', 'Run the tests.'),
            ('read_reply', {'heard': 'Read it.', 'session': '2', 'which': 'last'}),
        ], [yes, ask('selected', 'Stop.'), yes, ('read_reply', {'heard': 'Read it.', 'session': '2', 'which': 'last'}),
            ('list_sessions', {'heard': 'List.'})], 'natural')
        self.assertIn('exactly as written', prompts[1])
        self.assertIn('To session 2, Test two: Review it. Do not deploy. Shall I send it?', prompts[1])
        self.assertIn('To session 1, Test one: Review it. Do not deploy. Shall I send it?', prompts[2])
        self.assertIn('Sent to Test one. I will read', prompts[3])
        self.assertIn('To session 1, Test one: Run the tests.', prompts[4])
        self.assertIn('I dropped the waiting draft.', prompts[5])
        self.assertNotIn('exactly as written', prompts[5])
        self.assertIn('Nothing is waiting', prompts[7])
        self.assertIn('To session 2, Test two: Stop.', prompts[8])
        self.assertIn('Test two still says: example.', prompts[10])
        self.assertIn('2, Test two, selected.', prompts[11])
        self.assertEqual(self.fixture.sent, ['Review it. Do not deploy.', 'Stop.'])
        self.assertFalse(gate.ledger.unlocked())
        self.assertTrue(self.fixture.revoked)

    async def test_a_call_goes_on_after_an_own_answer(self):
        def answer(session):
            return 'answer', {'heard': 'What does it want?', 'session': session}
        yes = ('reply_to_draft', {'heard': 'Affirmative.', 'answer': 'affirmative'})
        prompts, _ = await self.conversations([
            answer('2'), answer('2'), ('instruct', {'heard': 'Tell it.', 'to': 'selected', 'message': 'Run the tests.'}), yes,
        ], [answer('2'), ('list_sessions', {'heard': 'List.'})], 'natural')
        self.assertIn('To session 2, Test two: Run the tests. Shall I send it?', prompts[3])
        self.assertEqual(self.fixture.sent, ['Run the tests.'])
        rows = [json.loads(l) for p in (self.root / 'calls').glob('*.jsonl') for l in p.read_text().splitlines()]
        self.assertEqual([r['before'] for r in rows if r['event'] == 'request'],
                         [None, 'Own answer 1.', 'Own answer 2.', None, None, 'Own answer 1.'])

    async def test_a_new_session_over_a_whole_call(self):
        def new(heard, message, name='umbra'):
            return 'start_session', {'heard': heard, 'agent': 'codex', 'group': 'studio', 'name': name, 'message': message}
        yes = ('reply_to_draft', {'heard': 'Affirmative.', 'answer': 'affirmative'})
        prompts, _ = await self.conversations([
            new('Start one.', 'none'), new('Run the tests.', 'Run the tests.'), yes, yes,
            ('instruct', {'heard': 'Tell it.', 'to': '2', 'message': 'Stop.'}),
        ], [('list_sessions', {'heard': 'List.'})], 'natural')
        self.assertIn('What should its first task be?', prompts[1])
        self.assertIn('exactly as written', prompts[2])
        self.assertIn('New codex session in studio, called umbra. Its first task: Run the tests. Shall I start it?', prompts[2])
        self.assertIn('Started umbra in studio.', prompts[3])
        self.assertIn('Nothing is waiting', prompts[4])
        self.assertIn('To session 2, Test two: Stop.', prompts[5])
        self.assertEqual([r['message'] for r in self.fixture.starts if r['action'] == 'start'], ['Run the tests.'])
        self.assertFalse(self.fixture.sent)

    async def test_a_condition_the_model_missed_is_not_lost(self):
        def said(heard):
            return 'reply_to_draft', {'heard': heard, 'answer': 'affirmative'}
        prompts, _ = await self.conversations([
            ('instruct', {'heard': 'Tell them.', 'to': '2', 'message': 'Run the tests.'}),
            said('Is it safe to send it?'),
            said('Yes, but do not push the branch.'),
            said('Affirmative.'),
        ], [('list_sessions', {'heard': 'List.'})], 'natural')
        self.assertIn('exactly as written', prompts[2])
        self.assertIn('I have not changed it. To session 2, Test two: Run the tests. Shall I send it as it is?', prompts[2])
        self.assertIn('To session 2, Test two: Run the tests. Do not push the branch. Shall I send it?', prompts[3])
        self.assertEqual(self.fixture.sent, ['Run the tests. Do not push the branch.'])

    async def test_emergency_stop_waits_for_a_request_in_progress(self):
        (self.root / 'doors').write_text(json.dumps({leg: str(uuid.uuid4()) for leg in ('7', '77', '9')}))
        gate = Gate(self.root, 'realtime')
        gate.channel = self.channel
        self.addCleanup(gate.ledger.db.close)
        held, rpc = asyncio.Event(), self.fixture.rpc

        async def slow(route, body=None):
            if route == 'context':
                await held.wait()
            return await rpc(route, body)
        self.agent.rpc = slow
        reading = asyncio.create_task(self.channel.request(self.call.request('list', 'i'), lambda: True))
        while not self.channel.busy:
            await asyncio.sleep(.01)
        stopping = asyncio.create_task(gate.panic())
        await asyncio.sleep(.3)
        self.assertFalse(gate.ledger.unlocked())
        self.assertFalse(self.fixture.revoked)
        held.set()
        await asyncio.wait_for(stopping, 5)
        await asyncio.gather(reading, return_exceptions=True)
        self.assertTrue(self.fixture.revoked)

    async def conversations(self, fresh, resume, mode='commands', probe=None):
        ready = asyncio.get_running_loop().create_future()
        doors = {leg: str(uuid.uuid4()) for leg in ('7', '77', '9')}
        (self.root / 'doors').write_text(json.dumps(doors))
        gate = Gate(self.root, 'realtime')
        gate.channel = self.channel
        self.addCleanup(gate.ledger.db.close)
        prompts = []
        calls = iter([fresh, resume])
        original_open = asyncio.open_connection
        original_read = Path.read_text

        async def provider(ws):
            # Only synthetic PCM, no microphone, credentials or outside network.
            requests = next(calls)
            turn = 0
            setup = json.loads(await ws.recv())
            check(setup['session']['tools'] == [])
            config = setup['session']['audio']['input']
            check(config['format'] == setup['session']['audio']['output']['format'] == {'type': 'audio/pcm', 'rate': 24000})
            transcribe = gate.channel.writer is not None and mode in ('commands', 'hybrid')
            check(('transcription' in config) == transcribe)
            if transcribe:
                check(config['transcription']['model'] == 'gpt-transcribe')
            await ws.send(json.dumps(dict(type='session.updated')))
            if probe:
                await ws.recv()  # greeting request
                ready.set_result(ws)
                await ws.wait_closed()
                return
            while True:
                message = json.loads(await ws.recv())
                if message['type'] == 'response.create':
                    response = message['response']
                    if response.get('conversation') == 'none':
                        # Only the natural profile sees the call. Its second listen never does.
                        item = [{'type': 'item_reference', 'id': f'turn{turn}'}]
                        check(response['input'][-1:] == item)
                        check(response['input'] == item or mode == 'natural' and 'turn' in response['metadata'])
                        # An agent's words come from the look around, never as something the phone said.
                        check(not any(self.fixture.reply in json.dumps(part) for part in response['input'] if part['type'] == 'message'))
                        name, arguments = requests[turn - 1][:2]
                        if 'quote' in response['metadata']:
                            check(mode in ('direct', 'natural') and response['metadata']['quote'] == f'turn{turn}')
                            check([tool['name'] for tool in response['tools']] == ['quote_caller'])
                            name, arguments = 'quote_caller', {'words': requests[turn - 1][2] if mode == 'direct'
                                                                else arguments.get('heard', 'Other words.')}
                        call = dict(type='function_call', name=name, status='completed',
                                    arguments=json.dumps(arguments))
                        await ws.send(json.dumps(dict(type='response.done', response=dict(
                            metadata=response['metadata'], output=[call], status='completed'))))
                        continue
                    # Only an answer in the phone's own words sees the call.
                    own = mode == 'natural' and requests[turn - 1:turn] and requests[turn - 1][0] == 'answer'
                    check(bool(response['input']) == bool(own) and response['tool_choice'] == 'none')
                    await ws.send(json.dumps(dict(type='response.created', response=dict(
                        id=str(turn), metadata=response['metadata']))))
                    prompts.append(message['response']['instructions'])
                    await ws.send(json.dumps(dict(type='response.output_audio.delta',
                        response_id=str(turn),
                        item_id='answer', delta=base64.b64encode(b'\x90' * 20 * MS).decode())))
                    if mode == 'natural':
                        spoken = f'Own answer {turn}.' if own else json.loads(response['instructions'].rsplit('\n', 1)[1])
                        await ws.send(json.dumps(dict(type='response.output_audio_transcript.done',
                                                      response_id=str(turn), transcript=spoken)))
                        await ws.send(json.dumps(dict(type='response.done', response=dict(
                            id=str(turn), metadata=response['metadata'], output=[], status='completed'))))
                    if turn == len(requests):
                        await ws.wait_closed()
                        return
                elif message['type'] == 'input_audio_buffer.append':
                    check(len(base64.b64decode(message['audio'])) == 20 * MS)
                    turn += 1
                    for event in ('input_audio_buffer.speech_started', 'input_audio_buffer.committed',
                                  'conversation.item.input_audio_transcription.completed'):
                        if mode in ('tools', 'direct', 'natural') and event.endswith('completed'):
                            continue
                        request = requests[turn - 1]
                        text = request if mode == 'commands' else request[-1]
                        await ws.send(json.dumps(dict(type=event, item_id=f'turn{turn}',
                            transcript=text if event.endswith('completed') else '')))

        async def redirect(host, port, **kwargs):
            if host == 'voice' and port == 9092:
                return await original_open('127.0.0.1', audio.sockets[0].getsockname()[1])
            check(host == '127.0.0.1')
            return await original_open(host, port, **kwargs)

        def private_read(path, *args, **kwargs):
            return 'synthetic-only' if str(path) == '/run/provider' else original_read(path, *args, **kwargs)

        async with asyncio.timeout(12), websockets.serve(provider, '127.0.0.1', 0) as remote, \
                await asyncio.start_server(voice.call, '127.0.0.1', 0) as audio, \
                await asyncio.start_server(gate.client, '127.0.0.1', 0) as pbx:
            url = 'ws://127.0.0.1:' + str(remote.sockets[0].getsockname()[1])
            with patch.dict(voice.os.environ, MODE='realtime', PHONE_DIALOGUE=mode), patch.object(voice, 'URL', url), \
                    patch.object(Path, 'read_text', private_read), patch.object(asyncio, 'open_connection', redirect):
                legs = ('7',) if probe else ('unknown', '7', '77', '9')
                for leg in legs:
                    reader, writer = await original_open('127.0.0.1', pbx.sockets[0].getsockname()[1])
                    try:
                        secret = uuid.UUID(doors[leg]).bytes if leg in doors else bytes(16)
                        await send(writer, 1, secret)
                        if probe:
                            await probe(await ready, reader, writer)
                            self.assertEqual(await reader.read(), b'')
                            while voice.busy or gate.active:
                                await asyncio.sleep(.01)
                            return gate
                        if leg in ('7', '77'):
                            self.assertEqual((await heard(reader))[0], SOUND)
                            for _ in fresh if leg == '7' else resume:
                                await send(writer, SOUND, bytes(20 * MS))
                                self.assertEqual((await heard(reader))[0], SOUND)
                            await send(writer, 0, b'')
                        # Every way a call can end must hang up the caller.
                        self.assertEqual((await reader.read())[-3:], bytes(3))
                        while voice.busy or gate.active:
                            await asyncio.sleep(.01)
                    finally:
                        writer.close()
                        await writer.wait_closed()
        rows = [json.loads(l) for p in (self.root / 'calls').glob('*.jsonl') for l in p.read_text().splitlines()]
        self.assertEqual([r['leg'] for r in rows if r['event'] == 'start'], ['7', '77'])
        self.assertEqual(sum(r['event'] == 'end' for r in rows), 2)
        self.assertTrue(all({'lost', 'gap'} <= set(r) for r in rows if r['event'] == 'end'))
        answers = [r['answered'] for r in rows if r['event'] == 'request']
        self.assertTrue(answers)
        # What an agent wrote is never copied into the journal.
        self.assertFalse([a for a in answers if self.fixture.reply in a])
        self.assertEqual(any(self.fixture.reply in p for p in prompts),
                         any(re.fullmatch(r'\(agent reply, \d+ characters\)', a) for a in answers))
        return prompts, gate

    async def assert_tones(self, reader):
        start = asyncio.get_running_loop().time()
        for hz in (950, 1400, 1800):
            samples = []
            for _ in range(17):
                kind, data = await asyncio.wait_for(frame(reader) if samples else heard(reader), 2)
                self.assertEqual((kind, len(data)), (SOUND, 20 * MS))
                samples.extend(struct.unpack('<480h', data))
            crossings = sum(a <= 0 < b for a, b in zip(samples, samples[1:]))
            self.assertAlmostEqual(crossings / .34, hz, delta=4)
            self.assertGreater(max(samples), 1000)
            self.assertLess(max(map(abs, samples)), 16000)
        self.assertEqual(await heard(reader), (0, b''))
        self.assertGreaterEqual(asyncio.get_running_loop().time() - start, .95)

    async def test_credit_tones_and_hangup(self):
        error = dict(code='insufficient_quota')
        for mode, event in [
            ('commands', dict(type='error', error=error)),
            ('hybrid', dict(type='conversation.item.input_audio_transcription.failed', error=error)),
            ('natural', dict(type='response.done', response=dict(status='failed',
                             status_details=dict(type='failed', error=error), metadata={'reader': '1'}))),
        ]:
            async def probe(ws, reader, writer):
                await ws.send(json.dumps(event))
                await self.assert_tones(reader)
            await self.conversations([], [], mode, probe)
        self.assertFalse(self.fixture.sent)

    async def test_credit_on_status_only_call(self):
        async def probe(ws, reader, writer):
            await ws.send(json.dumps(dict(type='response.done', response=dict(
                status='failed', status_details=dict(error=dict(code='insufficient_quota'))))))
            await self.assert_tones(reader)
        with patch.object(self, 'channel', Channel(self.state)), patch.object(voice, 'snapshot', return_value=[]):
            await self.conversations([], [], probe=probe)

    async def test_credit_caller_can_hang_up_during_tones(self):
        async def probe(ws, reader, writer):
            await ws.send(json.dumps(dict(type='error', error=dict(code='insufficient_quota'))))
            self.assertEqual((await heard(reader))[0], SOUND)
            await send(writer, 0, b'')
            self.assertLess(len(await reader.read()), 10 * (3 + 20 * MS))
        await self.conversations([], [], probe=probe)

    async def test_credit_only_from_structured_error(self):
        async def probe(ws, reader, writer):
            for status, error in [('cancelled', dict(code='insufficient_quota')),
                                  ('failed', dict(code='server_error', message='insufficient_quota')),
                                  ('failed', None)]:
                await ws.send(json.dumps(dict(type='response.done', response=dict(
                    status=status, status_details=dict(error=error)))))
            await ws.send(json.dumps(dict(type='error', error=dict(
                code='rate_limit_exceeded', message='insufficient_quota'))))
            self.assertEqual(await heard(reader), (0, b''))
        await self.conversations([], [], probe=probe)

    async def instruct(self, ws):
        await ws.send(json.dumps(dict(type='input_audio_buffer.committed', item_id='a')))
        await ws.send(json.dumps(dict(type='conversation.item.input_audio_transcription.completed',
                                      item_id='a', transcript='Tell session one: count apples.')))

    async def test_credit_on_other_answer_after_send(self):
        async def probe(ws, reader, writer):
            await self.instruct(ws)
            receipt = json.loads(await ws.recv())['response']
            self.assertIn('Accepted', receipt['instructions'])
            self.assertNotIn('exactly as written', receipt['instructions'])
            await ws.send(json.dumps(dict(type='response.done', response=dict(
                status='completed', metadata=receipt['metadata']))))
            await ws.send(json.dumps(dict(type='input_audio_buffer.committed', item_id='b')))
            await ws.send(json.dumps(dict(type='conversation.item.input_audio_transcription.completed',
                                          item_id='b', transcript='List sessions.')))
            other = json.loads(await ws.recv())['response']
            await ws.send(json.dumps(dict(type='response.done', response=dict(
                status='failed', metadata=other['metadata'],
                status_details=dict(error=dict(code='insufficient_quota'))))))
            await self.assert_tones(reader)
        await self.conversations([], [], probe=probe)
        self.assertEqual(self.fixture.sent, ['count apples.'])

    async def test_credit_during_send_or_on_receipt(self):
        forwarded = asyncio.Event()

        async def stalled(route, body=None):
            result = await self.fixture.rpc(route, body)
            if route == 'forward':
                forwarded.set()
                await asyncio.Future()
            return result

        for state in ('accepted', 'outcome_unknown', 'pending'):
            self.fixture.uncertain = state == 'outcome_unknown'
            if state == 'pending':
                self.agent.rpc = stalled

            async def probe(ws, reader, writer):
                await self.instruct(ws)
                if state == 'pending':
                    await forwarded.wait()
                    await ws.send(json.dumps(dict(type='error', error=dict(code='insufficient_quota'))))
                else:
                    receipt = json.loads(await ws.recv())['response']
                    await ws.send(json.dumps(dict(type='response.done', response=dict(
                        status='failed', metadata=receipt['metadata'],
                        status_details=dict(error=dict(code='insufficient_quota'))))))
                self.assertEqual(await heard(reader), (0, b''))
            gate = await self.conversations([], [], probe=probe)
            expected = 'accepted' if state == 'accepted' else 'outcome_unknown'
            self.assertEqual(gate.ledger.db.execute('SELECT state FROM delivery ORDER BY rowid DESC LIMIT 1')
                             .fetchone(), (expected,))
            rows = [json.loads(line) for p in (self.root / 'calls').glob('*.jsonl')
                    for line in p.read_text().splitlines()]
            self.assertEqual(rows[-2].get('outcome'), 'outcome_unknown')
            if state == 'outcome_unknown':
                self.assertEqual(rows[-3]['sent'], 'unknown')
        self.assertEqual(self.fixture.sent, ['count apples.'] * 3)
