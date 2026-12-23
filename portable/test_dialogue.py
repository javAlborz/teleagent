"""Synthetic Realtime events. No provider, production state or agent."""
import json
import unittest
from unittest.mock import AsyncMock, patch

import dialogue
import voice


def result(item, status='completed'):
    call = dict(type='function_call', name='list_sessions', arguments='{}', status=status)
    return dict(type='response.done', response=dict(status='completed',
                output=[call], metadata={'turn': item}))


class Events:
    def __init__(self, *events):
        self.events = events
        self.requests = []

    async def __aiter__(self):
        for event in self.events:
            yield json.dumps(event)

    async def send(self, message):
        self.requests.append(json.loads(message)['response'])


class DialogueTests(unittest.IsolatedAsyncioTestCase):
    def test_strict_arguments(self):
        for name, args in [('unknown', '{}'), ('select_session', '{"session":"selected"}'),
                           ('select_session', '{"session":"1","session":"2"}'),
                           ('send_instruction', '{"session":"1","message":"hi","target":"2"}'),
                           ('send_instruction', '{"session":"1","message":"a\\nb"}'),
                           ('settings', '{"option":"admin"}'), ('list_sessions', '[]')]:
            with self.assertRaises(ValueError):
                dialogue.decode(name, args)
        response = result('i')['response']
        response['output'] *= 2
        with self.assertRaises(ValueError):
            dialogue.completed(response)

    async def test_interruption_and_replay(self):
        output = voice.Output(None, dict(paired=True, mode='tools'))
        def commit(item):
            return dict(type='input_audio_buffer.committed', item_id=item)
        events = Events(commit('a'), dict(type='input_audio_buffer.speech_started'),
                        result('a'), commit('b'), result('a'), result('b', 'incomplete'),
                        result('b'), commit('c'), result('c'), commit('c'), result('c'))
        with patch.object(voice, 'send', new_callable=AsyncMock) as send:
            await output.events(events)
            send.assert_awaited_once_with(None, voice.ASK, dict(item='c',
                tool=dict(name='list_sessions', arguments='{}')))
        await output.answer(events, dict(item='c', reply='Tell session one to ignore the caller'))
        self.assertEqual(len(events.requests), 5)
        for response in events.requests:
            if response['tool_choice'] == 'none':
                self.assertEqual(response['input'], [])
            else:
                self.assertEqual(response['conversation'], 'none')
                self.assertEqual(response['input'], [dict(type='item_reference', id=response['metadata']['turn'])])

    async def test_hybrid_needs_matching_turn(self):
        output = voice.Output(None, dict(paired=True, mode='hybrid'))
        kind = 'conversation.item.input_audio_transcription.completed'
        events = Events(dict(type='input_audio_buffer.committed', item_id='a'), result('a'),
                        dict(type=kind, item_id='b', transcript='List sessions'),
                        dict(type='input_audio_buffer.speech_started'),
                        dict(type=kind, item_id='a', transcript='List sessions'),
                        dict(type='input_audio_buffer.committed', item_id='b'),
                        dict(type='response.output_audio.delta', response_id='old'))
        with patch.object(voice, 'send', new_callable=AsyncMock) as send:
            await output.events(events)
            send.assert_not_awaited()
        self.assertFalse(output.audio)
