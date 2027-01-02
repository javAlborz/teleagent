"""Synthetic Realtime events only. No credentials, network or live calls."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import voice
from frames import ASK, MS


MODE = dict(paired=True, mode='natural')
SPEECH = dict(type='input_audio_buffer.speech_started')
READY = dict(type='session.updated')


def turn(item, answer, heard):
    yield SPEECH
    yield dict(type='input_audio_buffer.committed', item_id=item)
    for key, name, args in [('turn', 'reply_to_draft', dict(answer=answer, heard=heard)),
                            ('quote', 'quote_caller', dict(words=heard))]:
        yield dict(type='response.done', response=dict(status='completed', metadata={key: item}, output=[dict(
            type='function_call', status='completed', name=name, arguments=json.dumps(args))]))


class Socket:
    def __init__(self, *events):
        self.events = events
        self.sent = []

    async def send(self, data):
        self.sent.append(json.loads(data))

    async def __aiter__(self):
        for event in self.events:
            yield json.dumps(event)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


class Recovery(unittest.IsolatedAsyncioTestCase):
    async def draft(self, exact=True):
        output = voice.Output(None, MODE)
        output.pending, output.named, output.read = 'a', 'old', 'old'
        text = 'To session 2, garden: Run tests. Shall I send it?'
        draft = dict(key='new', session=2, message='Run tests.', name='garden', aloud=text)
        await output.answer(Socket(), dict(item='a', reply=text, draft=draft))
        self.assertIsNone(output.read)
        self.assertIsNone(output.named)
        output.reading.update(exact=exact, complete=exact)
        output.talking = not exact
        output.played = 3000 * MS
        output.audio.extend(bytes(2000 * MS))
        output.item = 'one'
        return output

    async def test_wait_then_early_yes_only_resumes_the_tail(self):
        for resume in (('affirmative', 'Affirmative.'), ('unclear', 'Continue.')):
            output = await self.draft()
            with patch.object(voice, 'send', AsyncMock()) as gate:
                await output.events(Socket(*turn('b', 'unclear', 'Um, wait.')))
                self.assertIsNotNone(output.paused)
                self.assertIsNone(output.named)
                self.assertFalse(output.audio)
                await output.events(Socket(*turn('c', *resume)))
                gate.assert_not_awaited()
                self.assertIsNone(output.read)
                self.assertEqual(len(output.audio), 2000 * MS)
                output.audio.clear()
                output.settle()
                await output.events(Socket(*turn('d', 'affirmative', 'Affirmative.')))
                gate.assert_awaited_once()
                query = gate.await_args.args[2]
                self.assertEqual((query['item'], query['read'], query['quote']), ('d', 'new', 'Affirmative.'))

    async def test_an_incomplete_readback_restarts_and_negative_still_cancels(self):
        output = await self.draft(False)
        with patch.object(voice, 'send', AsyncMock()) as gate:
            await output.events(Socket(*turn('b', 'unclear', 'Wait.')))
            retry = Socket(*turn('c', 'affirmative', 'Affirmative.'))
            await output.events(retry)
            gate.assert_not_awaited()
            self.assertIn('Run tests.', retry.sent[-1]['response']['instructions'])
            self.assertFalse(output.reading['complete'])
            await output.events(Socket(*turn('d', 'unclear', 'Hold on.')))
            await output.events(Socket(*turn('e', 'negative', 'Negative.')))
            gate.assert_awaited_once()
            self.assertEqual(gate.await_args.args[2]['item'], 'e')
            self.assertIsNone(gate.await_args.args[2]['read'])
            self.assertIsNone(output.paused)

    async def test_skip_finished_audio_and_ignore_only_the_matching_late_cut(self):
        output = await self.draft()
        ws = Socket(SPEECH)
        await output.events(ws)
        cut, = ws.sent
        self.assertEqual(cut['type'], 'conversation.item.truncate')
        err = dict(type='error', error=dict(type='invalid_request_error', event_id=cut['event_id'],
                                            code='private', message='private'))
        with patch('builtins.print') as log:
            await output.events(Socket(err, dict(type='error', error=dict(code='response_cancel_not_active'))))
            self.assertNotIn('private', str(log.call_args_list))
            with self.assertRaisesRegex(voice.ProviderError, '^other$'):
                await output.events(Socket(err))
        output.item = 'drained'
        output.talking = False
        ws = Socket(SPEECH)
        await output.events(ws)
        self.assertFalse(ws.sent)

    async def test_controller_answer_while_disconnected_is_heard_once(self):
        output = await self.draft()
        output.pending = 'b'
        output.disconnect()
        output.held = dict(item='b', outcome=True, receipt=True, reply='Accepted.')
        ws = Socket(READY, READY)
        with patch.object(voice, 'send', AsyncMock()) as gate:
            await output.events(ws)
            gate.assert_not_awaited()
        result, = ws.sent
        self.assertIn('Accepted.', result['response']['instructions'])
        self.assertIsNone(output.held)
        self.assertIsNone(output.pending)

    async def test_active_reader_failure_requires_recovery(self):
        output = await self.draft()
        failed = dict(type='response.done', response=dict(status='failed', metadata=dict(reader=str(output.serial)),
                      status_details=dict(error=dict(code='server_error', message='private'))))
        with self.assertRaisesRegex(voice.ProviderError, '^server_error$'):
            await output.events(Socket(failed))

    async def test_preserve_first_frame_only_on_the_original_connection(self):
        for failed in (False, True):
            gate = asyncio.StreamReader()
            gate.feed_data(bytes([voice.SOUND, 0, 2, 1, 0]))

            class Connected(Socket):
                async def __aiter__(self):
                    yield json.dumps(READY)
                    await asyncio.sleep(.01)
                    gate.feed_data(bytes(3))
                    await asyncio.Future()

            active = Connected()
            sockets = [Socket(dict(type='error', error=dict(code='server_error'))), active] if failed else [active]
            with patch.object(voice.Path, 'read_text', return_value='fake'), \
                    patch.object(voice.websockets, 'connect', side_effect=sockets), \
                    patch.object(voice, 'send_audio', AsyncMock()), patch('builtins.print'):
                await asyncio.wait_for(voice.realtime(gate, None, MODE), 2)
            self.assertEqual(sum(m['type'] == 'input_audio_buffer.append' for m in active.sent), int(not failed))

    async def test_one_reconnect_discards_partial_listens_and_requires_a_new_readback(self):
        output = await self.draft()
        output.committed, output.read = 'a', 'new'
        output.consumed = {str(n) for n in range(201)}
        output.earlier = ['previous']
        output.parts = dict(quote='Affirmative.')
        output.scene = dict(windows=2)
        failed = dict(type='error', error=dict(code='private', message='private'))
        first = Socket(READY, failed)
        second = Socket(READY, *turn('b', 'affirmative', 'Affirmative.'), failed)
        with patch.object(voice.Path, 'read_text', return_value='fake'), patch.object(voice, 'Output', return_value=output), \
                patch.object(voice.websockets, 'connect', side_effect=[first, second]) as connect, \
                patch.object(voice, 'send_audio', AsyncMock()), patch.object(voice, 'send', AsyncMock()) as gate, \
                patch('builtins.print') as log:
            await asyncio.wait_for(voice.realtime(asyncio.StreamReader(), None, MODE), 2)
        self.assertEqual(connect.call_count, 2)
        self.assertEqual([json.loads(call.args[0])['action'] for call in log.call_args_list],
                         ['reconnect', 'resume', 'stop'])
        self.assertNotIn('private', str(log.call_args_list))
        self.assertIn('reconnected', second.sent[1]['response']['instructions'])
        references = [part['id'] for message in second.sent for part in message.get('response', {}).get('input', [])
                      if part['type'] == 'item_reference']
        self.assertEqual(references, ['b', 'b'])
        self.assertEqual(output.scene, dict(windows=2))
        gate.assert_awaited_once()
        _, kind, request = gate.await_args.args
        self.assertEqual((kind, request['turn'], request['read'], request['item']), (ASK, 202, None, 'b'))
