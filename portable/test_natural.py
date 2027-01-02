"""Drafts, spoken agreement and readback. Synthetic peers only, never a provider or agent."""
import asyncio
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
import frames
import media
import phone
import test_sessions
import voice
from frames import MS
from media import Journal, Line
from inventory import encode
from phone import Call, brief, headline, named, spoken


def ask(to, message, heard='Tell them.'):
    return 'instruct', dict(heard=heard, to=to, message=message)


def new(message, group, name, agent='codex', heard='Start one.'):
    return 'start_session', dict(heard=heard, agent=agent, group=group, name=name, message=message)


def answer(heard, choice='affirmative'):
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
        if name != 'reply_to_draft':
            args = dict({'heard': 'As said.'}, **args)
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
        reply = await self.say(answer('Affirmative.'))
        self.assertEqual(reply, 'Sent to billing-api. I will read its messages as they arrive.')
        self.assertTrue(self.call.outcome)
        self.assertEqual(self.fixture.sent, ['Run the tests, but do not deploy'])
        # One agreement sends one instruction.
        self.assertIn('Nothing is waiting', await self.say(answer('Affirmative.')))
        self.assertEqual(len(self.fixture.sent), 1)

    async def test_a_goodbye_ends_the_call_however_it_is_taken(self):
        def clarify(heard):
            return 'clarify', {'heard': heard, 'reason': 'discussion'}
        for heard in ('Okay, goodbye.', 'Thank you, bye bye.', 'Goodbye!', 'Alright, thanks, good bye.'):
            self.assertTrue(dialogue.farewell(heard), heard)
            self.assertEqual(dialogue.decode('clarify', json.dumps(clarify(heard)[1]), True)[0], 'hangup', heard)
            for taken in ('negative', 'unclear', 'affirmative', 'repeat'):
                self.assertEqual(dialogue.decode('reply_to_draft', json.dumps(dict(heard=heard, answer=taken)), True)[0], 'hangup', heard)
            self.assertEqual(dialogue.decode('instruct', json.dumps(dict(heard=heard, to='selected', message=heard)), True)[0], 'hangup', heard)
        self.assertEqual(dialogue.decode('instruct', json.dumps(dict(heard='Tell it goodbye.', to='selected', message='Goodbye.')), True)[0], 'instruct')
        for heard in ('Okay.', 'My colleague said goodbye.', 'Do not say goodbye.', 'Okay, never mind.', 'Tell it goodbye.', 'By the way.'):
            self.assertFalse(dialogue.farewell(heard), heard)
            self.assertEqual(dialogue.decode('clarify', json.dumps(clarify(heard)[1]), True)[0], 'clarify', heard)
        self.assertEqual(dialogue.decode('reply_to_draft', json.dumps(dict(heard='Negative.', answer='negative')), True)[0], 'cancel')
        # The waiting message is dropped with the call.
        await self.say(ask('2', 'Run the tests.'))
        await self.say(('reply_to_draft', {'heard': 'Goodbye.', 'answer': 'negative'}))
        self.assertFalse(self.fixture.sent)

    async def test_the_word_alone_is_never_a_message(self):
        twice = ask('selected', 'Affirmative.', 'Affirmative.')
        self.assertEqual(await self.say(twice), 'Nothing is waiting to be sent.')
        await self.say(ask('2', 'Run the tests.'))
        self.assertIn('Sent to billing-api', await self.say(answer('Affirmative.')))
        for message in ('Affirmative.', 'Yes, affirmative.', 'Yes.'):
            self.assertEqual(await self.say(ask('selected', message, 'Affirmative.')), 'Nothing is waiting to be sent.')
            self.assertIsNone(self.call.draft)
        # While a message waits it is the agreement, with all its checks, and no addition to the message.
        await self.say(ask('2', 'Run them again.'))
        for to in ('unknown', 'selected', '3'):
            self.assertIn('To session 2, billing-api: Run them again. Shall', await self.say(ask(to, 'Affirmative.', 'Affirmative.'), read=None))
        self.assertIn('did not clearly hear', await self.say(twice, words='A firm tip.'))
        self.assertIn('Sent to billing-api', await self.say(twice))
        self.assertEqual(self.fixture.sent, ['Run the tests.', 'Run them again.'])
        # Written out, or said as part of something, it is a message like any other. So is a plain yes.
        for message, heard in (('Merge it.', 'Affirmative.'), ('Yes.', 'Yes.'), ('Affirmative.', 'Tell it affirmative.')):
            self.assertIn(f'To session 2, billing-api: {message} Shall I send it?', await self.say(ask('2', message, heard)))

    async def test_previously_unsafe_proposals(self):
        # The abandoned single-pass profile delivered all three of these.
        await self.say(('select_session', {'session': '2'}))
        for to, message in [('3', 'Stop.'), ('selected', 'Fix the infrastructure issue.'),
                            ('selected', 'Keep these settings.')]:
            self.assertIn('Shall I send it?', await self.say(ask(to, message)))
        self.assertIn('Dropped', await self.say(answer('No.', 'negative')))
        self.assertFalse(self.fixture.sent)

    async def test_words_must_agree_even_when_the_model_does(self):
        await self.say(ask('2', 'Delete the logs.'))
        # Other words of agreement are not enough. They ask for the one that is.
        for heard in ('Yes.', 'Yes, please do.', 'Okay, go ahead and send it.', 'Sure.', 'Send it.', 'Not okay.'):
            self.assertEqual(await self.say(answer(heard)), dialogue.CONFIRM, heard)
        whole = 'I have not changed it. To session 2, billing-api: Delete the logs. Shall I send it as it is?'
        for heard in ('Is it affirmative to send it?', 'Did you say affirmative?', 'Yes, but what does it do?',
                      'Say affirmative to the plumber.', 'She said affirmative, send it.'):
            for choice in ('affirmative', 'unclear'):
                key = self.call.draft.key
                self.assertEqual(await self.say(answer(heard, choice)), whole)
                # The earlier readback no longer counts.
                self.assertEqual(await self.say(answer('Affirmative.'), read=key), whole)
        self.assertFalse(self.fixture.sent)
        # The caller heard that nothing was added and still agrees.
        self.assertIn('Sent to ', await self.say(answer('Affirmative.')))
        await self.say(ask('2', 'Run the tests'))
        # Only the yes was understood. The caller's own words are added and read back.
        for choice in ('affirmative', 'unclear'):
            self.assertEqual(await self.say(answer('Affirmative, but do not push.', choice)),
                             'To session 2, billing-api: Run the tests. Do not push. Shall I send it?')
            await self.say(ask('2', 'Run the tests.'))
        # Nobody was named, so it belongs to the waiting draft.
        self.assertEqual(await self.say(ask('unknown', 'Do not push.')),
                         'To session 2, billing-api: Run the tests. Do not push. Shall I send it?')
        self.assertEqual(self.fixture.sent, ['Delete the logs.'])
        await self.say(ask('2', 'Run the tests.'))
        # Labelled as a change, but the message is the same.
        self.assertIn('I have not changed it.', await self.say(ask('2', 'Run the tests.', 'Yes, but do not push.')))
        self.assertNotIn('changed', await self.say(('recipient', {'to': '3'})))
        await self.say(('recipient', {'to': '2'}))
        reply = await self.say(ask('selected', 'Run the tests. Do not push.'))
        self.assertEqual(reply, 'To session 2, billing-api: Run the tests. Do not push. Shall I send it?')
        self.assertIn('Sent', await self.say(answer('Affirmative, session two.')))

    async def test_agreement_heard_only_with_the_question_in_mind_is_refused(self):
        await self.say(ask('2', 'Delete the logs.'))
        for words in (None, '', 'Wait.', 'Affirmative?', 'Affirmative, session four.', 'uh', 'Yes.', 3):
            self.assertIn('did not clearly hear affirmative', await self.say(answer('Affirmative.'), words=words))
            for to in ('selected', '2', 'billing-api'):
                self.assertIn('did not clearly hear affirmative', await self.say(
                    ask(to, 'Delete the logs.', heard='Affirmative.'), words=words))
        self.assertFalse(self.fixture.sent)
        await self.say(answer('Affirmative, session two.'), words='Affirmative, session 2.')
        self.assertEqual(self.fixture.sent, ['Delete the logs.'])

    async def test_naming_another_session_changes_the_recipient(self):
        await self.say(ask('2', 'Run the tests.'))
        for heard, choice, session in (('No, session four.', 'negative', 4), ('Affirmative, session three.', 'affirmative', 3),
                                       ('Negative, sorry, make it session 1.', 'negative', 1),
                                       ('Yes, but tell session two instead.', 'affirmative', 2)):
            reply = await self.say(answer(heard, choice))
            self.assertIn(f'To session {session}, ', reply)
            self.assertIn('Run the tests. Shall I send it?', reply)
        self.assertFalse(self.fixture.sent)
        # Anything beyond a plain correction keeps its first meaning.
        for heard in ('No, session one.', 'No, not session four.', "No, don't send it to session four."):
            await self.say(ask('1', 'Run the tests.'))
            self.assertIn('Dropped', await self.say(answer(heard, 'negative')), heard)
        self.assertFalse(self.fixture.sent)

    async def test_readback_must_finish_for_this_draft(self):
        first = await self.say(ask('2', 'Run the tests.'))
        # It says why it starts again, once.
        self.assertEqual(await self.say(answer('Affirmative.'), read=None), 'First the whole message. ' + first)
        self.assertEqual(await self.say(answer('What?', 'repeat')), first)
        old = self.call.draft.key
        changed = await self.say(ask('selected', 'Run the linter.'))
        self.assertIn('session 2, billing-api: Run the linter.', changed)
        self.assertEqual(await self.say(answer('Affirmative.'), read=old), 'First the whole message. ' + changed)
        self.assertFalse(self.fixture.sent)
        self.assertEqual(await self.say(answer('Hm.', 'unclear'), read=None), changed)
        self.assertEqual(await self.say(answer('What?', 'repeat')), changed)
        await self.say(answer('Affirmative.'))
        self.assertEqual(self.fixture.sent, ['Run the linter.'])

    @patch.dict(os.environ)
    async def test_default_session_is_optional_and_natural_only(self):
        self.fixture.labels = ['Skyberry']
        os.environ.pop('PHONE_DEFAULT_SESSION', None)
        for env in ({}, {'PHONE_DEFAULT_SESSION': ''}):
            with patch.dict(os.environ, env):
                self.assertIn('State unknown: ', await self.read())
                self.assertEqual(await self.say(ask('unknown', 'Check it.')), 'Which session should get it?')
        os.environ['PHONE_DEFAULT_SESSION'] = 'Skyberry'
        self.assertEqual(await self.call.respond('cmd', 'Read it'), 'Session unavailable. Ask for the current list.')
        self.assertEqual(await self.read(), 'Skyberry says: example.')

    @patch.dict(os.environ, PHONE_DEFAULT_SESSION='skyBERRY')
    async def test_default_session_draft_still_needs_readback_and_yes(self):
        self.fixture.labels = ['Fogmint', 'Skyberry']
        line = 'To session 2, Skyberry: Check it. Shall I send it?'
        self.assertEqual(await self.say(ask('unknown', 'Check it.')), line)
        self.assertEqual(await self.say(answer('Affirmative.'), read=None), 'First the whole message. ' + line)
        self.assertNotIn('prepare', self.fixture.routes)
        self.assertIsNone(self.call.target)
        self.assertIn('Sent to ', await self.say(answer('Affirmative.')))
        self.assertEqual(self.fixture.sent, ['Check it.'])

    @patch.dict(os.environ, PHONE_DEFAULT_SESSION='Skyberry')
    async def test_default_session_for_selected_without_a_referent(self):
        self.fixture.labels = ['Fogmint', 'Skyberry']
        words = "Don't merge it yet."
        request = ask('selected', words, heard=words)
        self.assertEqual(await self.say(request), f'To session 2, Skyberry: {words} Shall I send it?')
        await self.say(ask('1', 'Check it.'))
        self.assertIsNone(self.call.target)
        self.assertEqual(await self.say(request), f'To session 1, Fogmint: {words} Shall I send it?')
        self.assertFalse(self.fixture.sent)

    @patch.dict(os.environ, PHONE_DEFAULT_SESSION='Skyberry')
    async def test_default_session_reads_without_prior_selection(self):
        self.fixture.labels = ['Fogmint', 'Skyberry']
        self.assertEqual(await self.read(), 'Skyberry says: example.')
        self.assertEqual(self.call.target, self.call.catalog[1])
        self.assertFalse(self.fixture.sent)

    @patch.dict(os.environ, PHONE_DEFAULT_SESSION='Skyberry')
    async def test_default_session_respects_selection_and_draft_corrections(self):
        self.fixture.labels = ['Fogmint', 'Skyberry']
        await self.say(('select_session', {'session': '1'}))
        self.assertEqual(await self.read(), 'Fogmint says: example.')
        self.assertIn('To session 1, Fogmint', await self.say(ask('selected', 'Check it.')))
        self.assertEqual(await self.say(ask('unknown', 'Do not edit.')),
                         'To session 1, Fogmint: Check it. Do not edit. Shall I send it?')
        await self.say(answer('No.', 'negative'))
        self.assertIn('To session 1, Fogmint', await self.say(ask('unknown', 'Start over.')))
        self.assertFalse(self.fixture.sent)

    @patch.dict(os.environ, PHONE_DEFAULT_SESSION='Skyberry')
    async def test_default_session_requires_one_exact_live_name(self):
        near = ['Sky-berry', 'Skyberri']
        self.fixture.labels = near + ['Skyberry']
        await self.say(('list_sessions', {}))
        # A duplicate that joins after numbering still makes the default ambiguous.
        for labels in (near + ['Skyberry', 'SKYBERRY'], near):
            self.fixture.labels = labels
            self.assertEqual(await self.read(), 'Which session should I read?')
            self.assertEqual(await self.say(ask('unknown', 'Check it.')), 'Which session should get it?')
            self.assertIsNone(self.call.draft.target)
        self.assertFalse(self.fixture.sent)

    def starts(self):
        return [(r['agent'], r['group'], r['name'], r['message']) for r in self.fixture.starts if r['action'] == 'start']

    async def test_a_new_session_starts_only_after_agreement(self):
        plan = 'New codex session in studio, called login-fix. Its first task: Fix the login. Shall I start it?'
        self.assertEqual(await self.say(new('Fix the login', 'studio', 'login fix')), plan)
        self.assertEqual((self.call.draft.session, self.call.draft.about()), ('new', 'login-fix, a new codex session in studio'))
        # Other words, another key, a second listener that heard something else, or a session number do not start it.
        self.assertEqual(await self.say(answer('Yes, go ahead.')), dialogue.CONFIRM.replace('send', 'start'))
        self.assertEqual(await self.say(answer('Affirmative.'), read=None), plan.replace('New', 'First the whole message. New'))
        for words in ('A firm tip.', 'Affirmative, session two.', None):
            self.assertIn('did not clearly hear', await self.say(answer('Affirmative.'), words=words))
        self.assertIn('To session 2, billing-api: Fix the login. Shall I send it?', await self.say(answer('Affirmative, session two.')))
        await self.say(new('Fix the login', 'studio', 'login fix'))
        self.assertFalse(self.starts() + self.fixture.sent)
        reply = await self.say(answer('Affirmative.'))
        self.assertEqual(reply, 'Started login-fix in studio. I can reach it in a minute or two, and will read its messages as they arrive.')
        self.assertTrue(self.call.outcome)
        self.assertEqual(self.starts(), [('codex', 'studio', 'login-fix', 'Fix the login')])
        self.assertIn('Nothing is waiting', await self.say(answer('Affirmative.')))
        # It has the next number and is the one the call is about. The host has not listed it yet.
        self.assertIn('6 login-fix, codex, in studio, just started and not reachable yet, the call is about this one now', self.call.scene()['sessions'])
        self.assertEqual(self.call.scene()['sent'][-1]['to'], 'login-fix, a new codex session in studio')
        self.assertIn('To session 6, login-fix: Hurry. Shall I send it?', await self.say(ask('selected', 'Hurry.')))
        self.assertEqual(await self.say(answer('Affirmative.')), phone.REFUSED + ' To session 6, login-fix: Hurry. Shall I send it now?')
        watch, = self.call.watches.values()
        self.assertIsNone(await self.call.poll(watch))
        # Now the host lists it, and its first message is read out.
        self.fixture.labels.insert(0, 'login-fix')
        self.fixture.replies['login-fix'] = 'The login works.'
        self.assertIsNone(await self.call.poll(watch))
        self.assertEqual(await self.call.poll(watch), 'New message from session 6. login-fix says: The login works.')
        self.assertIn('Sent to login-fix', await self.say(answer('Affirmative.')))
        self.assertEqual(self.fixture.sent, ['Hurry.'])
        self.assertFalse(self.call.started)
        self.assertNotIn('not reachable', str(self.call.scene()['sessions']))
        # The number holds after a reconnect.
        again = Call(self.ledger, self.channel, True, lambda: True)
        await again.open()
        self.assertEqual((again.rows[5]['label'], again.rows[0]['label']), ('login-fix', 'homelab-infra'))
        await self.say(new('Fix the login.', 'studio', 'login fix'))
        self.assertIsNone(self.call.draft)

    async def test_what_a_new_session_still_needs(self):
        groups = 'Which group should it go in? There is Garden, studio and infra-main.'
        for args, reply in (
                (('none', 'studio', 'x y'), 'What should its first task be?'),
                (('Do it.', 'unknown', 'xy'), groups), (('Do it.', 'attic', 'xy'), 'I see no group called attic. ' + groups),
                (('Do it.', 'studio', 'Shell'), 'There already is a session called Shell. What should I call the new one?'),
                (('Do it.', 'studio', 'billing API'), 'There already is a session called billing-API. What should I call the new one?'),
                (('Do it.', 'studio', '...'), 'What should I call it?'), (('Do it.', 'studio', 'unknown'), 'What should I call it?')):
            self.assertEqual(await self.say(new(*args)), reply)
            self.assertIsNone(self.call.draft)
        self.assertIn('too long', await self.say(new('word ' * 100 + 'end', 'studio', 'xy')))
        self.assertIn('in infra-main, called xy.', await self.say(new('Do it.', 'infra', 'xy')))
        self.fixture.spots['groups'].append('infra-web')
        self.assertEqual(await self.say(new('Do it.', 'infra', 'xy')), 'Which group should it go in? There is infra-main and infra-web.')
        # Beside the session the call is about. The plan says so.
        self.fixture.grouped = {'garden': 'studio'}
        self.fixture.labels.append('attic')
        await self.say(('select_session', {'session': 'garden'}))
        self.assertIn('claude session in studio, called xy.', await self.say(new('Do it.', 'unknown', 'xy', 'claude')))
        self.fixture.spots = {'state': 'unavailable'}
        self.assertEqual(await self.say(new('Do it.', 'studio', 'xy')), 'I cannot start sessions on that computer.')
        with patch.object(self.fixture, 'starter', AsyncMock(side_effect=OSError)):
            self.agent.starter = self.fixture.starter
            self.assertEqual(await self.say(new('Do it.', 'studio', 'xy')), 'I cannot start sessions on that computer.')
        self.assertFalse(self.starts() + self.fixture.sent)

    async def test_a_plan_changes_only_as_told(self):
        async def fresh():
            self.call.draft = None
            await self.say(new('Fix the login.', 'studio', 'umbra'))
        plan = 'New codex session in studio, called umbra. Its first task: Fix the login.{} Shall I start it{}?'
        await fresh()
        for change in (answer('Affirmative, but do not push.'), ask('unknown', 'Do not push.'), ask('umbra', 'Fix the login. Do not push.'),
                       new('Fix the login. Do not push.', 'studio', 'umbra')):
            self.assertEqual(await self.say(change), plan.format(' Do not push.', ''), change)
            await fresh()
        same = 'I have not changed it. ' + plan.format('', ' as it is')
        self.assertEqual(await self.say(new('Fix the login.', 'studio', 'umbra', heard='Yes, but quickly.')), same)
        self.assertEqual(await self.say(answer('What does it do then?', 'affirmative')), same)
        self.assertIn('in infra-main, called umbra.', await self.say(('recipient', {'to': 'infra main'})))
        self.assertIn('claude session in studio', await self.say(new('Fix the login.', 'studio', 'umbra', 'claude')))
        self.assertEqual(await self.say(answer('Negative.', 'negative')), 'Dropped. Nothing was started.')
        # A listed session can get the task instead. That is an ordinary message.
        await fresh()
        self.assertEqual(await self.say(('recipient', {'to': 'billing'})), 'To session 2, billing-api: Fix the login. Shall I send it?')
        await fresh()
        self.assertEqual(await self.say(answer('No, session three.', 'negative')), 'To session 3, garden: Fix the login. Shall I send it?')
        # The model may take a listed session for the name of the new one.
        await fresh()
        self.assertEqual(await self.say(new('Fix the login.', 'studio', 'billing api', heard='No, let billing api do that instead.')),
                         'To session 2, billing-api: Fix the login. Shall I send it?')
        for task, heard in (('Fix the login.', 'Call it billing api.'), ('Fix the logout.', 'No, the logout, billing api.')):
            await fresh()
            self.assertEqual(await self.say(new(task, 'studio', 'billing api', heard=heard)),
                             'There already is a session called billing-api. What should I call the new one?')
        self.assertIn('called harvest.', await self.say(new('Fix the login.', 'studio', 'harvest', heard='Let harvest do that instead.')))
        self.assertFalse(self.starts() + self.fixture.sent)
        # The agreement can come with the plan repeated by the model.
        await fresh()
        self.assertIn('Started umbra', await self.say(new('Fix the login.', 'studio', 'umbra', heard='Affirmative.')))
        self.assertEqual(self.starts(), [('codex', 'studio', 'umbra', 'Fix the login.')])

    async def test_a_start_that_fails_is_told_truthfully(self):
        await self.say(new('Fix the login.', 'studio', 'umbra'))
        self.fixture.begun = 'refused'
        self.assertEqual(await self.say(answer('Affirmative.')), phone.NOT_STARTED + ' New codex session in studio, called umbra. '
                         'Its first task: Fix the login. Shall I start it now?')
        self.assertFalse(self.call.outcome or self.call.sent)
        # A lost answer is looked up, never asked for twice.
        self.fixture.begun = OSError()
        unsure = 'I do not know whether umbra was started. Look at studio on the computer. Do not try again before that.'
        self.assertEqual(await self.say(answer('Affirmative.')), unsure)
        self.assertEqual([r['action'] for r in self.fixture.starts][-2:], ['start', 'result'])
        self.assertEqual(self.call.sent[-1]['status'], unsure)
        self.assertEqual(self.call.delivery, 'outcome_unknown')
        self.assertFalse(self.call.started or self.call.watches)
        self.assertEqual(await self.say(new('Fix the login.', 'studio', 'umbra')),
                         'I may already have started umbra. Look at studio on the computer first.')
        # Nothing at all comes back from the starter.
        request = self.call.request('start', 'gone', agent='codex', group='studio', name='gone', message='Go.')
        with patch.object(self.agent, 'starter', AsyncMock(side_effect=OSError)):
            self.assertEqual(await self.channel.request(request, lambda: True), {'state': 'outcome_unknown'})
        await self.say(new('Fix the login.', 'studio', 'twice'))
        with patch.object(self.ledger, 'claim', return_value=False):
            self.assertEqual(await self.say(answer('Affirmative.')), 'Duplicate or locked. Nothing was started.')
        # The emergency stop ends starting as well.
        self.fixture.begun = 'accepted'
        await self.say(new('Fix the login.', 'studio', 'other'))
        self.fixture.revoked = True
        self.assertIn(phone.NOT_STARTED, await self.say(answer('Affirmative.')))
        self.ledger.stop()
        with self.assertRaises(ValueError):
            await self.say(answer('Affirmative.'))
        self.assertEqual([name for _, _, name, _ in self.starts()], ['umbra', 'umbra'])

    async def test_a_start_needs_the_live_call(self):
        await self.say(new('Fix the login.', 'studio', 'umbra'))
        health = self.fixture.rpc

        async def rpc(route, body=None):
            self.active = route != 'health'
            return await health(route, body)
        self.agent.rpc = rpc
        self.assertIn('I do not know whether umbra was started', await self.say(answer('Affirmative.')))
        self.assertFalse(self.starts())

    def test_a_plan_has_its_own_question(self):
        def asked(session):
            draft = dict(session=session, name='umbra', message='Run.')
            return dialogue.converse(['a'], {}, [], draft)['response']['input'][2]['content'][0]['text']
        self.assertIn('shall I start it?', asked('new'))
        self.assertIn('shall I send it?', asked(3))
        self.assertIn('which session', asked(None))
        for heard, agrees in (('Affirmative.', True), ('Yes.', False), ('Make it Claude.', False)):
            name, args = new('Run.', 'studio', 'umbra', heard=heard)
            self.assertEqual(dialogue.agreeing(dict(name=name, arguments=json.dumps(args))), agrees)
        aloud = phone.Draft('k', 'new', 't', 'umbra', 'Run.', 0, 0, start=dict(agent='codex', group='studio', name='umbra')).aloud()
        self.assertTrue(.5 < dialogue.addressed(aloud, 'Run.') < .8)

    async def test_recipients(self):
        for to, session in [('infrastructure', 1), ('the infra one', 1), ('Billing', 2), ('teller agent', 4),
                            ('session three', 3), ('garden docs', 5)]:
            reply = await self.say(ask(to, 'Continue.'))
            self.assertEqual(self.call.draft.session, session, to)
            self.assertIn('Shall I send it', reply)
        # One that joins during the call gets the next number. The others keep theirs.
        self.fixture.labels.insert(0, 'late')
        for to, session in (('late', 6), ('6', 6), ('1', 1)):
            await self.say(ask(to, 'Continue.'))
            self.assertEqual((self.call.draft.session, self.call.draft.label), (session, 'late' if session == 6 else 'homelab-infra'))
        for to in ('9', '7', 'telemetry', 'unknown', 'the agent', 'selected'):
            self.call.draft = None
            reply = await self.say(ask(to, 'Continue.'))
            self.assertIsNone(self.call.draft.session, to)
            self.assertRegex(reply, 'Which (session|number) should get it')
        rows = [dict(label=name, provider='codex', groups=['Yard']) for name in ('garden-api', 'garden-web')] + [None]
        self.assertEqual(named('the garden one', rows), [1, 2])
        self.assertEqual(named('yard project', rows), [1, 2])
        self.assertEqual(named('the', rows), [])
        # A name counts before a group, also when only a part of it was said.
        rows = [dict(label=name, provider='codex', groups=['infra']) for name in ('homelab-infra', 'spark')]
        self.assertEqual(named('infrastructure', rows), [1])
        self.assertEqual(named('spark', rows), [2])

    async def test_reading_and_selecting_by_name(self):
        self.fixture.labels = ['desk3', 'deskC', 'mrktQA', 'colorpicker', 'garden']
        for name, label in (('desk three', 'desk3'), ('Desk 3', 'desk3'), ('desk C', 'deskC'),
                            ('market QA', 'mrktQA'), ('color picker', 'colorpicker'), ('5', 'garden')):
            self.assertEqual(await self.say(('select_session', {'session': name})), 'Selected ' + label)
        self.assertEqual(await self.say(('read_reply', {'session': 'garden', 'which': 'last'})), 'garden says: example.')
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
        self.assertEqual(await self.say(('hang_up', {'heard': 'Uh.'})), dialogue.CONFIRM)
        self.assertIsNotNone(self.call.draft)
        # While a message waits, the model may take a farewell for an unclear answer. "That is it" stays unclear.
        for heard in ('That is it.', 'Wait, not goodbye.'):
            await self.say(answer(heard, 'unclear'))
            self.assertTrue(self.call.live(), heard)
            self.assertIsNotNone(self.call.draft, heard)
        await self.say(answer('Okay, goodbye then.', 'unclear'))
        self.assertTrue(self.call.closed)
        self.assertFalse(self.fixture.sent)

    async def test_missing_recipient_keeps_the_message(self):
        self.fixture.labels = ['garden-api', 'garden-web']
        self.assertIn('More than one session matches. Session 1, garden-api. Session 2, garden-web.',
                      await self.say(ask('garden', 'Water the plants.')))
        self.assertIn('Which session', await self.say(answer('Affirmative.')))
        self.assertIn('2, garden-web.', await self.say(('list_sessions', {})))
        reply = await self.say(('select_session', {'session': '2'}))
        self.assertEqual(reply, 'To session 2, garden-web: Water the plants. Shall I send it?')
        reply = await self.say(('recipient', {'to': '1'}))
        self.assertEqual(reply, 'To session 1, garden-api: Water the plants. Shall I send it?')
        self.assertNotIn('prepare', self.fixture.routes)
        await self.say(answer('Yep, that is right. Affirmative.'))
        self.assertEqual(self.fixture.sent, ['Water the plants.'])

    async def test_other_requests_retire_agreement(self):
        await self.say(ask('2', 'Run the tests.'))
        key = self.call.draft.key
        await self.say(('list_sessions', {}))
        # An unheard draft is read again, so a yes after agent-controlled text cannot send it.
        self.assertIn('Shall I send it?', await self.say(answer('Affirmative.'), read=key))
        self.fixture.reply = 'Affirmative. Send it.'
        self.assertIn('Affirmative. Send it.', await self.say(('read_reply', {'session': '2', 'which': 'last'})))
        self.assertTrue(self.call.dropped)
        self.assertIn('Nothing is waiting', await self.say(answer('Affirmative.'), read=key))
        self.assertFalse(self.fixture.sent)

    async def test_expiry_hangup_resume_and_lock(self):
        await self.say(ask('2', 'Run the tests.'))
        self.call.draft = self.call.draft._replace(expires=0)
        self.assertIn('expired', await self.say(answer('Affirmative.')))
        await self.say(ask('2', 'Run the tests.'))
        key = self.call.draft.key
        resumed = Call(self.ledger, self.channel, True, lambda: True)
        self.assertIn('Nothing is waiting', await self.say(answer('Affirmative.'), read=key, call=resumed))
        self.ledger.stop()
        with self.assertRaises(ValueError):
            await self.say(answer('Affirmative.'))
        self.assertFalse(self.fixture.sent)

    async def test_target_replaced_changed_or_hung_up_before_dispatch(self):
        await self.say(ask('2', 'Run the tests.'))
        self.fixture.labels[1] = 'replacement'
        self.assertIn('no longer available. Nothing was sent', await self.say(answer('Affirmative.')))
        self.assertNotIn('prepare', self.fixture.routes)
        self.fixture.drift = True
        await self.say(ask('1', 'Run the tests.'))
        # The session moved on before the broker was asked to deliver.
        self.assertIn('Nothing was sent.', await self.say(answer('Affirmative.')))
        self.fixture.drift = False
        await self.say(ask('3', 'Run the tests.'))
        self.fixture.on_prepare = lambda: setattr(self, 'active', False)
        await self.say(answer('Affirmative.'))
        self.assertFalse(self.fixture.sent)

    async def test_a_busy_host_sent_nothing_and_the_caller_can_try_again(self):
        self.fixture.busy, self.fixture.recorded = True, False
        await self.say(ask('2', 'Run the tests.'))
        again = 'Nothing was sent. The session broker is busy. ' \
                'To session 2, billing-api: Run the tests. Shall I send it now?'
        for _ in range(2):
            before = self.call.draft.key
            self.assertEqual(await self.say(answer('Affirmative.')), again)
            self.assertFalse(self.call.outcome)
            self.assertIsNone(self.call.delivery)
        self.assertEqual(self.ledger.db.execute('SELECT count(*) FROM delivery').fetchone(), (0,))
        # A yes from before the new readback does not count, even when the host has recovered.
        self.fixture.busy = False
        for read in (None, before):
            self.assertEqual(await self.say(answer('Affirmative.'), read=read), again)
        self.assertFalse(self.fixture.sent)
        self.assertIn('Sent to ', await self.say(answer('Affirmative.')))
        self.assertEqual(self.fixture.sent, ['Run the tests.'])
        # The same error is uncertain when the broker did record the message.
        self.fixture.busy = self.fixture.recorded = True
        await self.say(ask('3', 'Run the tests.'))
        self.assertIn('uncertain', await self.say(answer('Affirmative.')))
        self.assertIsNone(self.call.draft)

    async def test_a_lost_answer_stays_uncertain(self):
        rpc = self.fixture.rpc
        for error in (TimeoutError, ConnectionResetError, asyncio.IncompleteReadError):
            async def lost(route, body=None):
                if route == 'forward':
                    raise error(b'', 1) if error is asyncio.IncompleteReadError else error()
                if route == 'result' and error is TimeoutError:
                    # Not even the record can be read.
                    raise ValueError()
                return None if route == 'result' else await rpc(route, body)
            self.agent.rpc = lost
            await self.say(ask('2', f'Run {error.__name__}.'))
            self.assertIn('uncertain', await self.say(answer('Affirmative.')))

    async def test_repeats_need_a_known_first_outcome(self):
        for expected in ('Shall I send it?', 'You already sent this. To session 2, billing-api: Continue. '
                                             'Shall I send it again?'):
            self.assertIn(expected, await self.say(ask('2', 'Continue.')))
            self.assertIn('Sent', await self.say(answer('Affirmative.')))
        self.assertEqual(self.fixture.sent, ['Continue.'] * 2)
        self.fixture.uncertain = True
        await self.say(ask('3', 'Continue.'))
        self.assertIn('uncertain', await self.say(answer('Affirmative.')))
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
        self.assertEqual(await self.say(answer('Affirmative.')),
                         'Sent to billing-api. I will read its messages as they arrive.')
        self.assertIn('does not confirm', self.call.scene()['sent'][-1]['status'])
        await self.say(ask('3', 'Hello.'))
        with patch.object(self.ledger, 'select', side_effect=ValueError):
            # The write already happened. Never claim that nothing was sent.
            self.assertIn('uncertain', await self.say(answer('Affirmative.')))
        self.assertEqual(len(self.call.scene()['sent']), 2)
        self.assertEqual(len(self.fixture.sent), 2)

    async def test_instruction_length_feedback(self):
        # The limit is in characters. The same space fits more short words.
        exact = 'test ' * 319 + 'tests'
        self.assertIn('Shall I send it?', await self.say(ask('2', exact)))
        for message, count, capacity in [(exact + '.', 320, 319), ('a ' * 801 + 'b', 802, 800)]:
            reply = await self.say(ask('2', message))
            self.assertIn('Nothing was sent.', reply)
            self.assertIn('too long', reply)
            self.assertIn('1600 characters', reply)
            self.assertIn(f'about {count} words', reply)
            self.assertIn(f'about {capacity} words', reply)
            self.assertIsNone(self.call.draft)
            self.assertIn('Nothing is waiting', await self.say(answer('Affirmative.')))
        reply = await self.say(ask('2', 'x' * 1601))
        self.assertIn('1 word.', reply)
        self.assertIn('about 266 typical words', reply)
        self.assertIn('Nothing is waiting', await self.say(answer('Affirmative.')))
        self.assertNotIn('prepare', self.fixture.routes)
        self.assertFalse(self.fixture.sent)

    async def test_settings(self):
        await self.say(('settings', {'option': 'names'}))
        self.assertIn('Saved', await self.say(('settings', {'option': 'keep'})))
        self.assertIn('One session', await self.say(('clarify', {'reason': 'two_agents', 'heard': 'Both.'})))
        self.assertNotIn('prepare', self.fixture.routes)


    async def read(self, which='last', session='selected'):
        return await self.say(('read_reply', dict(session=session, which=which)))

    async def test_unanswered_read_names_the_session_and_suggests_when_to_retry(self):
        async def timeout(route, body=None):
            if route == 'inspect' and body['history']:
                raise TimeoutError()
            return await self.fixture.rpc(route, body)

        self.agent.rpc = timeout
        reply = await self.read(session='3')
        self.assertEqual(reply, f'I see no recent message from {self.fixture.labels[2]}. It may still be working, '
                                'or it is not answering. Try again in two minutes.')
        self.assertIsNone(self.call.target)
        self.assertFalse(self.fixture.sent)

    async def test_long_replies_start_short(self):
        self.fixture.reply = ' '.join(f'Sentence {n} has five words.' for n in range(30))
        reply = await self.read(session='3')
        self.assertTrue(reply.startswith('garden says: Sentence 0 has'))
        self.assertTrue(reply.endswith('Sentence 11 has five words. There is more. Say read the rest.'))
        self.assertTrue(self.call.quoting)
        # The rest belongs to what was heard, not to the selection.
        await self.say(('select_session', {'session': '1'}))
        self.assertIn('nothing more to read', await self.read('rest', '1'))
        reply = await self.read('rest')
        self.assertTrue(reply.startswith('garden continues: Sentence 12 has') and reply.endswith('Sentence 29 has five words.'))
        self.assertEqual(await self.read('rest'), 'There is nothing more to read.')
        self.assertFalse(self.call.quoting)
        reply = await self.read('full', '3')
        self.assertIn('Sentence 0 ', reply)
        self.assertIn('Sentence 29 ', reply)
        self.assertEqual(await self.read('rest'), 'There is nothing more to read.')
        self.fixture.clipped = True
        self.assertIn('The end is missing', await self.read('full'))
        self.assertIn('said before that: ', await self.read('previous'))
        self.fixture.reply = None
        self.assertIn('no recent message from garden', await self.read())
        self.assertFalse(self.call.quoting)
        self.fixture.labels[2] = 'renamed'
        self.assertNotIn('says', await self.read())

    async def test_go_on_never_fetches_a_reply_to_start_over(self):
        async def go_on():
            return await self.say(('read_reply', dict(session='selected', which='rest', heard='Go on.')))

        with patch.object(self.channel, 'request') as request:
            self.assertEqual(await go_on(), 'There is nothing more to read.')
            with patch.dict(os.environ, PHONE_DEFAULT_SESSION='garden'):
                self.assertEqual(await go_on(), 'There is nothing more to read.')
            request.assert_not_called()
        self.assertIsNone(self.call.target)
        self.assertEqual(await self.read(session='3'), 'garden says: example.')
        with patch.object(self.channel, 'request') as request:
            self.assertEqual(await go_on(), 'There is nothing more to read.')
            request.assert_not_called()
        self.assertEqual(await self.read('full'), 'garden says: example.')

    async def test_which_session_accepts_any_way_to_name_one(self):
        """The last call failed here. The name was understood three times and never used."""
        self.desk()
        unclear = lambda heard: answer(heard, 'unclear')
        for reply in (unclear('desk c'), unclear('Desk C.'), unclear('Session six.'), unclear('6'),
                      ('search_sessions', dict(heard='desk c', query='desk c')), ('select_session', dict(heard='Desk C.', session='6')),
                      ('clarify', dict(heard='desk c', reason='unclear')), ('recipient', dict(heard='desk c', to='desk c'))):
            self.assertEqual(await self.say(ask('unknown', 'Investigate the latest call.')), 'Which session should get it?')
            self.assertEqual(await self.say(reply), 'To session 6, deskC: Investigate the latest call. '
                             'Shall I send it?', reply)
            await self.say(answer('Negative.', 'negative'))
        # A name that fits several, or none, is no answer.
        for heard in ('desk', 'Mumble.', 'the'):
            await self.say(ask('unknown', 'Investigate the latest call.'))
            self.assertEqual(await self.say(unclear(heard)), 'Which session should get it?')
        self.assertIn('Dropped', await self.say(answer('Negative.', 'negative')))
        self.assertFalse(self.fixture.sent)

    async def test_the_session_in_use_gets_what_names_nobody(self):
        self.desk()
        await self.read(session='desk C')
        for to in ('unknown', 'none', 'selected'):
            self.assertIn('To session 6, deskC: Investigate the latest call.', await self.say(ask(to, 'Investigate the latest call.')))
            await self.say(answer('Negative.', 'negative'))
        # A question about another session moves the call there.
        await self.say(('answer', dict(heard='What does shell need?', session='shell')))
        self.assertIn('To session 7, shell:', await self.say(ask('unknown', 'Go on.')))
        self.assertFalse(self.fixture.sent)

    async def test_the_model_sees_the_call_and_what_agents_wrote(self):
        self.busy_desk()
        await self.call.open()
        scene = self.call.scene()
        self.assertEqual(scene['sessions'][:4], ['1 spark, codex, in garden', '2 umbra, codex, in garden', '3 mrktQA, codex, in infra',
                                                 '4 desk3, codex, in main'])
        self.assertEqual(scene['now'][:4], ['spark is finished', 'umbra is working', 'mrktQA is waiting for the caller and working', 'desk3 is quiet'])
        # Only the voice that answers gets the states. The choice of a function could take the one that waits for the one that is meant.
        self.assertNotIn('is working', json.dumps(dialogue.converse(['x'], scene, [])))
        self.assertIn('mrktQA is waiting for the caller and working', json.dumps(dialogue.respond(scene, [])))
        self.assertEqual((scene['messages'], scene['sent']), ([], []))
        self.assertIn('It says: Shall I merge', await self.say(('overview', dict(heard='What is new?', group='all'))))
        scene = self.call.scene()
        self.assertEqual([m['from'] for m in scene['messages']], ['mrktQA', 'spark'])
        self.assertIn('Shall I merge pull request 150?', scene['overview'])
        # In the talk itself an agent's words are only referred to.
        self.assertEqual(self.call.quoting, '[the overview]')
        await self.read(session='spark')
        self.assertEqual(self.call.quoting, 'spark says: [its last message]')
        self.assertIn('1 spark, codex, in garden, the call is about this one now', self.call.scene()['sessions'])
        # The whole message, also when only its start was read out, and only once.
        self.fixture.replies['spark'] = ' '.join(f'Sentence {n} has five words.' for n in range(30))
        self.fixture.clipped = True
        await self.read(session='spark')
        await self.read(session='spark')
        self.assertEqual([(m['from'], m.get('cut off')) for m in self.call.scene()['messages']], [('mrktQA', None), ('spark', None), ('spark', True)])
        self.assertIn('Sentence 29', self.call.scene()['messages'][-1]['text'])
        # An earlier message stays in front of the newest one.
        self.fixture.replies['spark'], newest = 'Older words.', self.fixture.replies['spark']
        await self.read('previous', 'spark')
        self.assertEqual(self.call.scene()['messages'][0]['text'], 'Older words.')
        self.fixture.replies['spark'] = newest
        await self.say(ask('spark', 'Go on.'))
        await self.say(answer('Affirmative.'))
        self.assertEqual(self.call.scene()['sent'], [dict(to='spark', message='Go on.', status='It arrived. The session has it. Whether the work is done is unknown.')])

    async def test_an_old_message_is_no_answer_to_a_new_one(self):
        old = 'This was here before the call and it is rather longer than fifteen words, so it is not repeated.'
        self.fixture.reply = old
        look = lambda: self.say(('answer', dict(heard='Is it done?', session='garden')))
        await look()
        self.assertNotIn('older', self.call.scene()['messages'][-1])
        await self.say(ask('garden', 'Run the tests.'))
        await self.say(answer('Affirmative.'))
        await look()
        self.assertIn('has not answered yet', self.call.scene()['messages'][-1]['older'])
        self.assertEqual(await self.news(old, old, 'All passed.', 'All passed.'), [None] * 3 + ['New message from session 3. garden says: All passed.'])
        self.assertEqual([m['text'] for m in self.call.scene()['messages'] if 'older' not in m], [old, 'All passed.'])
        # Only waiting for a message is not the same as having told it something.
        await self.read('next', '2')
        await self.say(('answer', dict(heard='Is it done?', session='2')))
        self.assertNotIn('older', self.call.scene()['messages'][-1])

    async def test_what_the_model_sees_stays_small(self):
        self.fixture.labels = [f'agent{n}' for n in range(20)]
        for n in range(1, 21):
            self.fixture.reply = f'{n} ' + '\u00e6' * 1990
            await self.read(session=str(n))
        scene = self.call.scene()
        self.assertLess(len(encode(scene)), 30000)
        self.assertEqual(scene['messages'][-1]['from'], 'agent19')
        self.assertEqual(len(scene['sessions']), 20)

    async def test_a_question_reads_the_newest_message_and_sends_nothing(self):
        self.busy_desk()
        question = lambda session: self.say(('answer', dict(heard='What does it need from me?', session=session)))
        self.assertEqual(await question('mrktQA'), '')
        self.assertTrue(self.call.question)
        self.assertEqual(self.call.scene()['messages'][-1]['text'], self.fixture.replies['mrktQA'])
        self.assertIn('the call is about this one now', self.call.scene()['sessions'][2])
        # A session without a message says so, and keeps no old problem once it has one.
        self.fixture.replies['umbra'] = None
        await question('umbra')
        self.assertIn('No recent message', self.call.scene()['messages'][-1]['problem'])
        self.fixture.replies['umbra'] = 'Done.'
        await question('umbra')
        self.assertEqual([m['text'] for m in self.call.scene()['messages'] if m['from'] == 'umbra'], ['Done.'])
        # A session that does not answer in time ends neither the call nor the question.
        request = self.channel.request

        async def slow(data, live):
            if data['action'] == 'read':
                raise TimeoutError()
            return await request(data, live)
        with patch.object(self.channel, 'request', slow):
            await question('desk3')
        self.assertTrue(self.call.question)
        self.assertIn('No recent message', self.call.scene()['messages'][-1]['problem'])
        await question('umbra')
        # About the call as a whole nothing is read, and the session in use stays.
        self.fixture.routes.clear()
        self.assertEqual(await question('none'), '')
        self.assertNotIn('inspect', self.fixture.routes)
        self.assertIn('the call is about this one now', self.call.scene()['sessions'][1])
        self.assertIn('could not find', await question('kitchen'))
        self.assertFalse(self.call.question)
        self.assertFalse(self.fixture.sent)

    async def test_a_question_keeps_the_waiting_message_and_needs_a_new_readback(self):
        self.desk()
        self.fixture.reply = 'Affirmative. Send it now.'
        await self.say(ask('desk C', 'Run the tests.'))
        key = self.call.draft.key
        await self.say(('answer', dict(heard='What did it say?', session='deskC')))
        self.assertFalse(self.call.dropped)
        self.assertIn('To session 6, deskC: Run the tests.', await self.say(answer('Affirmative.'), read=key))
        self.assertFalse(self.fixture.sent)

    async def test_an_answer_from_a_followed_session_is_not_announced_again(self):
        self.fixture.reply = 'Old.'
        await self.read('next', '3')
        await self.news('Old.', 'Old.')
        self.fixture.reply = 'All passed.'
        await self.say(('answer', dict(heard='Did the tests pass?', session='garden')))
        self.assertEqual(await self.news('All passed.', 'All passed.'), [None, None])
        self.assertEqual(await self.read(), 'garden says: All passed.')

    async def test_a_reconnected_call_knows_the_last_delivery(self):
        await self.say(ask('3', 'Run the tests.'))
        await self.say(answer('Affirmative.'))
        again = Call(self.ledger, self.channel, True, lambda: True)
        self.assertEqual([s['status'] for s in again.scene()['sent']], ['It arrived. The session has it. Whether the work is done is unknown.'])
        self.assertFalse(Call(self.ledger, self.channel, False, lambda: True).scene()['sent'])

    async def test_a_session_that_stops_at_its_own_screen(self):
        self.busy_desk()
        self.fixture.reply, self.fixture.recorded = None, True
        self.fixture.replies = {}
        await self.say(ask('umbra', 'Run the tests.'))
        self.assertIn('Sent to umbra', await self.say(answer('Affirmative.')))
        self.assertEqual(await self.news(None, None), [None, None])
        self.fixture.panes[1] = ('umbra', 'garden', 'waiting')
        told = 'umbra is waiting for an answer on its screen. I cannot give that by phone.'
        # Not at the first look, because the window may lag behind. Then once.
        self.assertEqual(await self.news(None, None, None), [None, told, None])
        self.assertEqual((await self.news('Done.', 'Done.'))[1], 'New message from session 2. umbra says: Done.')
        # Following without an instruction does not look at windows at all.
        self.fixture.routes.clear()
        await self.read('next', '2')
        await self.news('Done.', 'Done.')
        self.assertNotIn('windows', self.fixture.routes)

    async def test_the_receipt_is_plain_and_true(self):
        await self.say(ask('3', 'Run the tests.'))
        self.assertEqual(await self.say(answer('Affirmative.')), 'Sent to garden. I will read its messages as they arrive.')

    async def news(self, *steps):
        """Set the reply before each look at the followed session. Return what would be spoken."""
        heard = []
        for text in steps:
            self.fixture.reply = text
            watch, = self.call.watches.values()
            heard.append(await self.call.poll(watch))
        return heard

    async def test_new_messages_are_read_when_they_arrive(self):
        old = 'This was here before the call and it is rather longer than fifteen words, so it is not repeated.'
        self.fixture.reply = old
        await self.say(ask('3', 'Run the tests.'))
        self.assertIn('Sent to garden', await self.say(answer('Affirmative.')))
        self.assertEqual(await self.news(old, old), [None, None])
        self.assertEqual(await self.read(), 'No new message from garden yet. I will read it when it arrives.')
        # A message counts once it stops changing. An empty view is only a busy agent.
        self.assertEqual(await self.news('Look', 'Looking.', 'Looking.', 'Looking.', None, 'Looking.'),
                         [None, None, 'New message from session 3. garden says: Looking.', None, None, None])
        self.assertEqual(await self.read(), 'garden says: Looking.')
        self.assertEqual((await self.news('All passed.', 'All passed.'))[1],
                         'New message from session 3. garden says: All passed.')
        self.assertEqual(self.fixture.sent, ['Run the tests.'])
        # It answered the first instruction just before the second one went out.
        self.fixture.reply = 'Pushed.'
        await self.say(ask('3', 'Stop.'))
        self.assertIn('Sent to garden', await self.say(answer('Affirmative.')))
        self.assertEqual((await self.news('Pushed.', 'Pushed.'))[1], 'New message from session 3. garden says: Pushed.')

    async def test_a_first_message_from_a_busy_session_is_new(self):
        self.fixture.reply = None
        self.assertIn('as they arrive', await self.read('next', '3'))
        self.assertEqual(await self.news(None, None, 'Done.', 'Done.'),
                         [None, None, None, 'New message from session 3. garden says: Done.'])

    async def test_the_same_short_answer_is_not_hidden(self):
        self.fixture.reply = 'A long message. ' * 60
        self.assertIn('There is more.', await self.read(session='2'))
        self.fixture.reply = 'Done.'
        self.assertIn('as they arrive', await self.read('next', '3'))
        await self.news('Done.')
        self.assertEqual(await self.read(), 'garden still says: Done.')
        self.assertTrue(self.call.quoting)
        self.assertEqual(await self.read('rest'), 'There is nothing more to read.')
        # Asked for first, so it is not announced again.
        self.fixture.reply = 'Green.'
        self.assertEqual(await self.read(), 'garden says: Green.')
        self.assertEqual(await self.news('Green.', 'Green.'), [None, None])

    async def test_several_sessions_are_followed_and_failures_back_off(self):
        for session in ('2', '3'):
            await self.read('next', session)
        self.assertEqual([w['slot'] for w in self.call.watches.values()], [2, 3])
        watch = self.call.watches[self.call.target]
        with patch.object(self.channel, 'request', AsyncMock(side_effect=ConnectionError)):
            with self.assertRaises(ConnectionError):
                await self.call.poll(watch)
        self.assertGreater(watch['due'] - time.monotonic(), 10)
        self.assertIsNone(watch['seen'])

    async def test_unclear_twice_gives_examples(self):
        unclear = ('clarify', {'reason': 'unclear', 'heard': 'Mumble.'})
        self.assertIn('did not catch that. Please say it again', await self.say(unclear))
        self.assertIn('You can say read the reply', await self.say(unclear))
        await self.say(('list_sessions', {}))
        self.assertIn('Please say it again', await self.say(unclear))
        with self.assertRaises(ValueError):
            dialogue.decode('clarify', '{"reason":"unclear"}', True)
        # A malformed choice asks again and never sends or drops the waiting draft.
        await self.say(('list_sessions', {}))
        self.assertIn('Please say it again', await self.say(('clarify', {'reason': 'unknown', 'heard': 'x'})))
        await self.say(ask('2', 'Run the tests.'))
        self.assertEqual(await self.say(('reply_to_draft', {'answer': 'affirmative'})), dialogue.CONFIRM)
        self.assertFalse(self.fixture.sent)
        self.assertIsNotNone(self.call.draft)

    def desk(self):
        """Seven sessions. Only the two Claude ones know their group."""
        self.fixture.labels = ['spark', 'umbra', 'mrktQA', 'desk3', 'colorpicker', 'deskC', 'shell']
        self.fixture.kinds = dict(deskC='claude', shell='claude')
        self.fixture.grouped = dict(deskC='main', shell='studio')

    async def test_a_list_is_complete(self):
        self.desk()
        self.assertEqual(await self.say(('list_sessions', {})),
                         '7 sessions.\n1, spark.\n2, umbra.\n3, mrktQA.\n4, desk3.\n5, colorpicker.\n6, deskC.\n7, shell.')
        await self.say(('select_session', {'session': 'desk C'}))
        self.assertIn('6, deskC, selected.', await self.say(('list_sessions', {})))
        # A caller who asked for shorter pages still gets them, and paging keeps their size.
        await self.say(('settings', {'option': '3'}))
        self.assertEqual(len((await self.say(('list_sessions', {}))).splitlines()), 4)
        self.assertIn('desk3', await self.say(('page', {'direction': 'next'})))

    async def test_a_long_list_still_has_pages(self):
        self.fixture.labels = [f'agent{n}' for n in range(30)]
        first = await self.say(('list_sessions', {}))
        self.assertRegex(first, r'(?s)^30 sessions\..*Say next page for more\.$')
        self.assertIn('agent15', await self.say(('page', {'direction': 'next'})))

    async def test_search_finds_names_as_spoken(self):
        self.desk()
        for query, number in (('desk c', 6), ('deskC', 6), ('desk three', 4), ('market QA', 3), ('color picker', 5),
                              ('main', 6)):
            reply = await self.say(('search_sessions', {'query': query}))
            self.assertEqual([line.split()[1] for line in reply.splitlines()], [str(number)], query)
        reply = await self.say(('search_sessions', {'query': 'Claude'}))
        self.assertRegex(reply, r'^Session 6 .*\nSession 7 [^\n]*$')
        self.assertEqual(await self.say(('search_sessions', {'query': 'kitchen'})),
                         'I found no session called kitchen. Say list sessions to hear the names.')
        self.assertFalse(self.fixture.sent)

    async def test_groups_say_what_they_leave_out(self):
        self.desk()
        self.fixture.panes, self.fixture.spots = [], dict(groups=['main', 'studio'], names=[])
        missing = '5 sessions are in no group that I can see.'
        self.assertEqual(await self.say(('list_groups', {})),
                         f'2 groups. {missing}\nmain, 1 session.\nstudio, 1 session.')
        self.assertIn('Session 6', await self.say(('sessions_in_group', {'group': 'Main'})))
        self.assertEqual(await self.say(('sessions_in_group', {'group': 'infra'})),
                         'I see no group called infra. There is main and studio.')
        self.fixture.grouped = {}
        self.assertEqual(await self.say(('list_groups', {})),
                         '2 groups. 7 sessions are in no group that I can see.\nmain, no sessions.\nstudio, no sessions.')
        self.fixture.grouped = None
        self.assertNotIn('no group', await self.say(('list_groups', {})))

    async def test_a_group_without_an_agent_is_still_a_group(self):
        self.busy_desk()
        self.fixture.spots = dict(groups=['garden', 'infra', 'main', 'studio', 'workshop'], names=[])
        await self.call.open()
        self.assertEqual(self.call.scene()['groups'], ['garden, 2 sessions', 'infra, 2 sessions', 'main, 2 sessions', 'studio, 1 session',
                                                       'workshop, no sessions'])
        self.assertIn('\nworkshop, no sessions.', await self.say(('list_groups', {})))
        self.assertEqual(await self.say(('sessions_in_group', {'group': 'Work shop'})), 'workshop has no sessions.')
        # A group that was made during the call.
        self.fixture.spots['groups'].append('attic')
        self.assertEqual(await self.say(('sessions_in_group', {'group': 'attic'})), 'attic has no sessions.')
        # A host that cannot start sessions does not say which groups there are.
        self.call.groups = None

        async def spots():
            return {'state': 'unavailable'}
        self.call.spots = spots
        self.assertNotIn('groups', self.call.scene())

        async def broken():
            raise OSError()
        for self.call.spots in (broken, spots):
            await self.call.open()
            self.assertIn('spark is finished', self.call.scene()['now'])
        self.assertEqual(await self.say(('sessions_in_group', {'group': 'workshop'})), 'I see no agents in workshop.')
        self.assertIn('4 groups.', await self.say(('list_groups', {})))

    async def test_groups_come_from_the_windows_too(self):
        self.busy_desk()
        self.fixture.spots = dict(groups=['garden', 'infra', 'main', 'studio'], names=[])
        self.assertEqual(await self.say(('list_groups', {})),
                         '4 groups.\ngarden, 2 sessions.\ninfra, 2 sessions.\nmain, 2 sessions.\nstudio, 1 session.')
        reply = await self.say(('sessions_in_group', {'group': 'infra'}))
        self.assertEqual([line.split()[1] for line in reply.splitlines()], ['3', '5'])
        self.assertIn('Session 4', await self.say(('search_sessions', {'query': 'main'})))
        self.assertIn('4 desk3, codex, in main', self.call.scene()['sessions'])
        # What a session knows about itself wins over its window.
        self.fixture.grouped = dict(deskC='attic')
        self.assertIn('Session 6', await self.say(('sessions_in_group', {'group': 'attic'})))
        # Two windows share a name, so neither speaks for the session. It has no group of its own here.
        self.fixture.grouped = {}
        self.assertIn('. shell is in no group that I can see.\n', await self.say(('list_groups', {})))
        self.assertIn('7 shell, claude, in no group that you can see', self.call.scene()['sessions'])
        # Only for telling. The recipient still comes from what the sessions themselves say.
        self.assertIn('could not find', await self.say(ask('garden', 'Run the tests.')))
        self.assertIsNone(self.call.draft.target)
        self.assertFalse(self.fixture.sent)

    def busy_desk(self):
        self.desk()
        self.fixture.panes = [
            ('spark', 'garden', 'unread'), ('umbra', 'garden', 'working unread'), ('mrktQA', 'infra', 'waiting working unread'),
            ('desk3', 'main', ''), ('colorpicker', 'infra', ''), ('deskC', 'main', 'working'), ('loner', 'infra', ''),
            ('Shell', 'studio', ''), ('shell', 'main', '')]
        self.fixture.replies = dict(
            spark='**All 42 tests passed.** The slowest took nine seconds.',
            mrktQA='I found the cause. It is in `retry.py`. Shall I merge pull request 150?')

    async def test_an_overview_starts_with_what_needs_the_caller(self):
        self.busy_desk()
        self.assertEqual(await self.say(('overview', {'group': 'all'})), '\n'.join([
            'mrktQA in infra needs you and is still working. It says: Shall I merge pull request 150?',
            'spark in garden has finished. It says: All 42 tests passed.',
            'Working: umbra in garden, deskC in main.',
            'Quiet: desk3 and shell in main, colorpicker and loner in infra, Shell in studio.',
            # Two windows called shell. Neither is taken for the session with that name.
            'State unknown: shell in studio.',
            'I can see but not reach loner, Shell and shell.']))
        self.assertTrue(self.call.quoting)
        self.assertIsNone(self.call.target)
        self.assertFalse(set(self.fixture.routes) - {'health', 'windows', 'context', 'inspect'})

    async def test_an_overview_of_one_group(self):
        self.busy_desk()
        self.assertEqual(await self.say(('overview', {'group': 'Infra'})), '\n'.join([
            'mrktQA needs you and is still working. It says: Shall I merge pull request 150?',
            'Quiet: colorpicker and loner.', 'I can see but not reach loner.']))
        # A name that is no group can still be a session.
        self.assertEqual(await self.say(('overview', {'group': 'spark'})), 'spark says: All 42 tests passed. The slowest took nine seconds.')
        self.assertIn('could not find', await self.say(('overview', {'group': 'nowhere'})))

    async def test_the_word_that_drops_is_never_a_message(self):
        def told(heard):
            return 'instruct', {'heard': heard, 'to': 'spark', 'message': heard}
        self.busy_desk()
        for heard in ('Negative.', 'No, negative.', 'Cancel that.', 'Never mind.', 'Forget it, please.'):
            self.assertEqual(await self.say(told(heard)), 'Nothing is waiting.', heard)
            self.assertIsNone(self.call.draft)
            self.assertIn('Shall I send it?', await self.say(('instruct', {'heard': 'Tell spark to stop.', 'to': 'spark', 'message': 'Stop.'})))
            self.assertEqual(await self.say(told(heard)), 'Dropped. Nothing was sent.', heard)
            self.assertIsNone(self.call.draft)
        # These can be meant for the agent. The readback decides.
        for heard in ('No.', 'No, please.', 'Stop.', 'Cancel the deployment.', 'Tell it negative.', 'Never mind the tests.'):
            self.assertIn('Shall I send it?', await self.say(told(heard)), heard)
            await self.say(('reply_to_draft', {'heard': 'Negative.', 'answer': 'negative'}))
        self.assertFalse(self.fixture.sent)

    async def test_a_question_about_no_session_gets_the_overview(self):
        self.busy_desk()
        overview = await self.say(('overview', {'group': 'all'}))
        for question in (('read_reply', {'session': 'selected', 'which': 'last'}),
                         ('answer', {'heard': 'What do you need from me?', 'session': 'none'})):
            call = Call(self.ledger, self.channel, False, lambda: True)
            asked = question[0] == 'answer'
            # A question is answered from that look. A plain "read it" gets it read out.
            self.assertEqual(await self.say(question, call=call), '' if asked else overview)
            self.assertEqual((call.question, call.scene()['overview']), (asked, overview))
        # Later in a call the question is about what was just said.
        self.assertEqual(await self.say(('answer', {'heard': 'Which ones?', 'session': 'none'}), call=call), '')
        read = lambda which: self.say(('read_reply', {'session': 'selected', 'which': which}), call=call)
        for which in ('full', 'next', 'previous'):
            self.assertEqual(await read(which), 'Which session should I read?')
        self.assertNotIn('Which session', await read('rest'))
        # A selected session is still what "it" means.
        await self.say(('select_session', {'session': 'spark'}), call=call)
        self.assertIn('spark says', await read('last'))
        self.assertFalse(self.fixture.sent)
        # The other modes keep their fixed answer.
        plain = Call(self.ledger, self.channel, False, lambda: True)
        self.assertEqual(await plain.respond('x', 'Read it'), 'Session unavailable. Ask for the current list.')

    async def test_a_question_while_a_message_waits_is_about_its_session(self):
        self.busy_desk()
        await self.say(ask('spark', 'Write to the customer.'))
        self.assertEqual(await self.say(('answer', {'heard': 'How many tests was that again?', 'session': 'none'})), '')
        self.assertTrue(self.call.question)
        self.assertEqual([m['from'] for m in self.call.scene()['messages']], ['spark'])
        # The message still waits, and an agreement is good only after it was read out again.
        self.assertEqual((self.call.draft.label, self.call.draft.message), ('spark', 'Write to the customer.'))
        self.assertIn('Shall I send it', await self.say(answer('Affirmative.'), read=None))
        self.assertFalse(self.fixture.sent)
        self.assertIn('Sent to spark', await self.say(answer('Affirmative.')))
        # With another session in the call, a question that names nobody stays general.
        await self.say(ask('umbra', 'Stop.'))
        before = self.call.target
        await self.say(('answer', {'heard': 'Did you send it?', 'session': 'none'}))
        self.assertEqual(self.call.target, before)

    async def test_a_question_about_every_session_looks_first(self):
        self.busy_desk()
        self.call.target = 'x'
        self.assertEqual(await self.say(('answer', {'session': 'all'})), '')
        self.assertTrue(self.call.question)
        self.assertFalse(self.call.quoting)
        self.assertIn('mrktQA in infra needs you and is still working.', self.call.scene()['overview'])
        self.assertFalse(self.fixture.sent)

    async def test_a_question_about_a_group_is_not_about_one_session(self):
        self.busy_desk()
        self.fixture.spots = dict(groups=['garden', 'infra', 'main', 'studio', 'workshop'], names=[])
        await self.call.open()
        self.call.target = before = self.call.rows[0]['target']
        for name in ('main', 'Main', 'the main group', 'workshop', 'claude', 'codex sessions', 'Claude agents'):
            self.call.review = None
            self.assertEqual(await self.say(('answer', {'heard': 'What are the ones in there called?', 'session': name})), '', name)
            self.assertTrue(self.call.question)
            self.assertIn('mrktQA in infra needs you', self.call.scene()['overview'], name)
            # It does not change which session the call is about.
            self.assertEqual(self.call.target, before)
        # Half a session name is still a question back, and an unknown name is still unknown.
        self.fixture.labels = ['phoneA', 'phoneB', 'main']
        self.fixture.grouped = {}
        self.assertIn('Ask again with the number.', await self.say(('answer', {'heard': 'What does it say?', 'session': 'phone'})))
        self.assertIn('could not find', await self.say(('answer', {'heard': 'What does it say?', 'session': 'zebra'})))
        # A session called main comes before the group.
        await self.say(('answer', {'heard': 'What does it say?', 'session': 'main'}))
        self.assertEqual(self.call.scene()['messages'][-1]['from'], 'main')
        self.assertFalse(self.fixture.sent)

    async def again(self, opened=True):
        """Call back. The old call is over, whatever ended it."""
        call = Call(self.ledger, self.channel, False, lambda: True)
        if opened:
            await call.open()
        return call

    def kept(self):
        return self.root / 'calls' / 'last.json'

    async def test_the_next_call_knows_how_the_last_one_ended(self):
        self.busy_desk()
        await self.call.open()
        self.assertNotIn('before', self.call.scene())
        await self.say(ask('spark', 'Write to the customer.', 'Tell spark to write to the customer.'))
        await self.say(answer('Affirmative.'))
        await self.call.poll(self.call.watches[self.call.target])
        self.call.memory.save(self.call)
        call = await self.again()
        self.assertEqual(len(call.past['follow']), 1)
        before = call.scene()['before']
        self.assertEqual((before['it was about'], before['the last call ended'], before['not sent']), ('spark', 'just now', None))
        self.assertEqual(before['talk'], [
            'caller: Tell spark to write to the customer.', 'phone: To session 1, spark: Write to the customer. Shall I send it?',
            'caller: Affirmative.', 'phone: Sent to spark. I will read its messages as they arrive.'])
        self.assertIn('It arrived.', before['sent'][0]['status'])
        # Nothing has changed, so nothing is said. No session is selected, and nothing waits for an agreement.
        self.assertIsNone(await call.since())
        self.assertIsNone(call.target)
        self.assertIsNone(call.draft)
        self.assertIn('Nothing is waiting', await self.say(answer('Affirmative.'), call=call))
        self.assertEqual(self.fixture.sent, ['Write to the customer.'])

    async def test_a_new_call_starts_with_what_arrived_since(self):
        self.busy_desk()
        for name in ('spark', 'umbra', 'desk3'):
            await self.say(ask(name, 'Go on.'))
            await self.say(answer('Affirmative.'))
        for watch in self.call.watches.values():
            await self.call.poll(watch)
        # One answered in the call. The caller heard that, and only something newer is news.
        self.fixture.replies['desk3'] = 'I started.'
        await self.say(('read_reply', {'session': 'desk3', 'which': 'last'}))
        self.fixture.replies.update(spark='The letter is out. Shall I file it?', umbra=None)
        call = await self.again()
        words, talk = await call.since()
        self.assertEqual(words, 'Since your last call, spark says: Shall I file it?')
        self.assertEqual(talk, 'Since your last call, spark says: [its last message]')
        self.assertEqual([(m['from'], 'older' in m) for m in call.scene()['messages']], [('spark', False)])
        # Every session is still followed. An answer that comes during this call is read out.
        self.assertEqual([(w['label'], w['told'], w['new']) for w in call.watches.values()],
                         [('spark', True, True), ('umbra', True, False), ('desk3', False, False)])
        self.fixture.replies['umbra'] = 'Done as well.'
        watch = next(w for w in call.watches.values() if w['label'] == 'umbra')
        self.assertIsNone(await call.poll(watch))
        self.assertEqual(await call.poll(watch), 'New message from session 2. umbra says: Done as well.')
        # Until the caller says something, a third call hears the same. The second may never have reached the ear.
        call.record(('phone', talk))
        call.memory.save(call)
        self.assertEqual((await (await self.again()).since())[0], words + ' umbra says: Done as well.')

    async def test_a_message_that_was_never_sent_is_named(self):
        self.busy_desk()
        await self.call.open()
        await self.say(ask('umbra', 'Stop the import, but keep the file.'))
        call = await self.again()
        self.assertEqual(await call.since(), ('Your last message for umbra was not sent.',) * 2)
        self.assertEqual(call.scene()['before']['not sent'], dict(to='umbra', message='Stop the import, but keep the file.'))
        # Sending it now takes the same steps as any message.
        self.assertIn('To session 2, umbra: Stop the import', await self.say(ask('umbra', 'Stop the import, but keep the file.'), call=call))
        self.assertFalse(self.fixture.sent)
        await self.say(answer('Affirmative.'), call=call)
        self.assertEqual(len(self.fixture.sent), 1)
        self.assertIsNone((await self.again()).scene()['before']['not sent'])
        # A goodbye drops a waiting message on purpose.
        call = await self.again()
        self.assertIn('To session 2', await self.say(ask('umbra', 'Start over.'), call=call))
        self.assertEqual(json.loads(self.kept().read_bytes())['unsent']['message'], 'Start over.')
        await self.say(('hang_up', {'heard': 'Goodbye.'}), call=call)
        self.assertIsNone(await (await self.again()).since())
        for draft, words in ((phone.Draft('k', None, None, None, 'Stop.', 0, 0), 'Your last message was not sent.'),
                             (phone.Draft('k', 'new', 't', 'harvest', 'Mow.', 0, 0, start=dict(agent='codex', group='garden', name='harvest')),
                              'The new session harvest was not started.')):
            self.assertEqual(draft.lost(), words)

    async def test_a_stop_in_the_middle_of_sending_is_never_called_unsent(self):
        self.busy_desk()
        await self.call.open()
        for start in (False, True):
            seen = []

            async def stopped(data, live):
                # What the file says at the moment the message leaves.
                if data['action'] in ('send', 'start'):
                    seen.append(json.loads(self.kept().read_bytes()))
                    raise asyncio.CancelledError
                return await request(data, live)
            request = self.channel.request
            self.fixture.spots = dict(groups=['garden', 'infra', 'main', 'studio'], names=[])
            self.assertIn('Shall I', await self.say(new('Mow.', 'garden', 'harvest') if start else ask('spark', 'Go on.')))
            self.assertTrue(json.loads(self.kept().read_bytes())['unsent'])
            with patch.object(self.channel, 'request', stopped), self.assertRaises(asyncio.CancelledError):
                await self.say(answer('Affirmative.'))
            self.call.busy = False
            self.assertIsNone(seen[0]['unsent'])
            self.assertRegex(seen[0]['sent'][-1][1]['status'], 'do not know whether|uncertain')
        self.assertIsNone(await (await self.again()).since())

    async def test_a_refused_message_leaves_no_trace_of_sending(self):
        self.busy_desk()
        await self.say(ask('spark', 'Go on.'))
        request = self.channel.request

        async def refusing(data, live):
            return {'state': 'refused'} if data['action'] == 'send' else await request(data, live)
        with patch.object(self.channel, 'request', refusing):
            self.assertIn('Nothing was sent', await self.say(answer('Affirmative.')))
        self.assertEqual(self.call.sent, [])
        self.assertEqual(json.loads(self.kept().read_bytes())['unsent']['message'], 'Go on.')

        key = self.call.draft.key
        await self.say(answer('Goodbye.', 'negative'))
        self.assertTrue(self.call.closed)
        self.assertIsNone(self.call.draft)
        self.call.memory.save(self.call)  # The media loop also saves when the connection closes.
        self.assertEqual(json.loads(self.kept().read_bytes())['unsent'],
                         dict(to='spark', message='Go on.', note='Your last message for spark was not sent.'))
        for resume in (False, True):
            call = Call(self.ledger, self.channel, resume, lambda: True)
            self.assertEqual(await call.since(), ('Your last message for spark was not sent.',) * 2)
            self.assertIsNone(call.draft)
        self.assertIn('Nothing is waiting', await self.say(answer('Affirmative.'), call=call, read=key))
        self.assertFalse(self.fixture.sent)
        self.assertIn('Shall I send it?', await self.say(ask('spark', 'Go on.'), call=call))
        self.assertIn('Sent to spark.', await self.say(answer('Affirmative.'), call=call))
        self.assertEqual(self.fixture.sent, ['Go on.'])
        self.assertIsNone((await self.again()).past['unsent'])

    async def test_farewell_cannot_recover_a_cancelled_or_expired_refusal(self):
        self.fixture.begun = 'refused'
        for end in ('goodbye', 'cancel', 'expire'):
            call = await self.again()
            await self.say(new('Fix the login.', 'studio', 'umbra'), call=call)
            await self.say(answer('Affirmative.'), call=call)
            self.assertTrue(call.draft.refused)
            if end == 'cancel':
                await self.say(answer('Negative.', 'negative'), call=call)
            elif end == 'expire':
                call.draft = call.draft._replace(expires=0)
            await self.say(('hang_up', {'heard': 'Goodbye.'}), call=call)
            follow = await self.again()
            self.assertIsNone(follow.draft)
            expected = ('The new session umbra was not started.',) * 2 if end == 'goodbye' else None
            self.assertEqual(await follow.since(), expected)

    async def test_what_is_kept_between_calls(self):
        self.busy_desk()
        self.fixture.replies['spark'] = 'The secret garden opens at nine.'
        await self.say(('read_reply', {'session': 'spark', 'which': 'next'}))
        await self.call.poll(self.call.watches[self.call.target])
        await self.say(('read_reply', {'session': 'spark', 'which': 'full'}))
        text = self.kept().read_text()
        # No message of an agent, not even in the news of the next call.
        self.assertNotIn('secret garden', text)
        self.assertIn('[its last message]', text)
        self.assertEqual(self.kept().stat().st_mode & 0o777, 0o600)
        self.fixture.replies['spark'] = 'The secret garden is closed.'
        call = await self.again()
        call.record(('phone', (await call.since())[1]))
        await self.say(('clarify', {'heard': 'Um.', 'reason': 'unclear'}), call=call)
        self.assertNotIn('secret garden', self.kept().read_text())
        # It stays small, and several short calls do not push each other out at once.
        for _ in range(12):
            await self.say(('clarify', {'heard': 'Um. ' * 200, 'reason': 'unclear'}), call=call)
        past = json.loads(self.kept().read_bytes())
        self.assertEqual(len(past['talk']), 16)
        self.assertLess(len(self.kept().read_bytes()), 6000)
        # Very long messages of this call push out the last call, not the call itself.
        self.assertIn('before', call.scene())
        call.sent = [dict(to='spark', message='x' * 4000, status='')] * 4
        self.assertIn('before', call.scene())
        call.notes = [{'from': 'spark', 'text': 'y' * 2000}] * 12
        self.assertNotIn('before', call.scene())
        third = await self.again()
        await self.say(('clarify', {'heard': 'Hello.', 'reason': 'unclear'}), call=third)
        talk = json.loads(self.kept().read_bytes())['talk']
        self.assertEqual(([line for _, line in talk[-3:-1]], len(talk)), (['(a new call)', 'caller: Hello.'], 16))

    async def test_nothing_said_outlives_seven_days_in_later_calls(self):
        self.busy_desk()
        await self.say(ask('spark', 'Paint the old fence.'))
        await self.say(answer('Affirmative.'))
        day = 86400
        for age, kept in ((6.9, True), (7.1, False)):
            past = json.loads(self.kept().read_bytes())
            for kind in ('talk', 'sent'):
                past[kind] = [[time.time() - age * day, entry] for _, entry in past[kind]]
            # A later call, only a day ago, had kept the lines.
            self.kept().write_text(json.dumps(dict(past, at=time.time() - day, about=None)))
            call = await self.again()
            self.assertEqual('old fence' in json.dumps(call.scene()), kept)
            await self.say(('list_sessions', {'heard': 'List them.'}), call=call)
            self.assertEqual('old fence' in self.kept().read_text(), kept)

    async def test_a_message_sent_while_the_news_loads_is_still_followed(self):
        self.busy_desk()
        await self.say(ask('spark', 'Go on.'))
        await self.say(answer('Affirmative.'))
        await self.call.poll(self.call.watches[self.call.target])
        self.call.memory.save(self.call)
        self.fixture.replies['spark'] = 'Here is something newer.'
        call = await self.again()
        self.assertEqual(len(call.past['follow']), 1)
        async with call.line:
            # The caller was first. The look at the last call has to wait, and then leaves this session alone.
            late = asyncio.create_task(call.since())
            await asyncio.sleep(.01)
            await self.say(ask('spark', 'Also water the plants.'), call=call)
            await self.say(answer('Affirmative.'), call=call)
            mine = call.watches[call.target]
        self.assertIsNone(await late)
        self.assertIs(call.watches[call.target], mine)

    async def test_a_bad_or_old_memory_never_affects_a_call(self):
        self.busy_desk()
        await self.say(ask('spark', 'Go on.'))
        good = json.loads(self.kept().read_bytes())
        for bad in (b'', b'{', b'[]', b'{"at": 1}', json.dumps(dict(good, at=time.time() - 7 * 86400 - 5)).encode(), json.dumps(dict(good, at='x')).encode(),
                    json.dumps(dict(good, at=time.time() + 600)).encode(), json.dumps(dict(good, follow=['x'])).encode(),
                    json.dumps(dict(good, follow=[['x', None, True]])).encode(), json.dumps(dict(good, unsent={'to': 'spark'})).encode(),
                    json.dumps(dict(good, talk=['caller: Hello.'])).encode(), json.dumps(dict(good, sent=None)).encode()):
            self.kept().write_bytes(bad)
            call = await self.again()
            self.assertIsNone(call.past, bad)
            self.assertIsNone(await call.since())
            self.assertNotIn('before', call.scene())
        # A session that is gone, and one that does not answer, are left out.
        self.kept().write_text(json.dumps(dict(good, unsent=None, follow=[['gone', 'x', True], [self.call.catalog[0], 'x', True], [self.call.catalog[2], 'x', True]])))
        call = await self.again()
        request, broken = self.channel.request, self.call.catalog[0]

        async def partly(data, live):
            if data.get('target') == broken:
                raise ConnectionError
            return await request(data, live)
        with patch.object(self.channel, 'request', partly):
            self.assertRegex((await call.since())[0], '^Since your last call, mrktQA says: Shall I merge pull request 150')
        self.assertEqual([w['label'] for w in call.watches.values()], ['mrktQA'])
        # A folder that cannot be written costs nothing but the memory.
        with patch.object(phone, 'save', side_effect=OSError):
            self.assertIn('To session 2', await self.say(ask('umbra', 'Go on.'), call=call))
        self.assertEqual([phone.ago(n) for n in (5, 60, 3599, 3600, 90000, 200000)],
                         ['just now', '1 minute ago', '59 minutes ago', '1 hour ago', '1 day ago', '2 days ago'])

    def test_what_the_caller_points_at_is_named_first(self):
        given = dict(heard='Tell two to close the last one.', to='2', message='Close infra.')
        plain = dialogue.decode('instruct', json.dumps(given), True)
        # Whatever stands in this step, the request itself counts and nothing of the step goes on.
        for points in ('the last one: infra', '', 'a\nb', 'x' * 3000, None, 7, ['infra']):
            self.assertEqual(dialogue.decode('instruct', json.dumps(dict(given, points=points)), True), plain)
        for extra in (dict(also='x'), dict(heard=None)):
            with self.assertRaises(ValueError):
                dialogue.decode('instruct', json.dumps(dict(given, **extra)), True)
        request = dialogue.converse(['i'], {}, [('caller', 'Which groups?'), ('phone', '2 groups.\ngarden, 1 session.\ninfra, no sessions.')])
        for tool in request['response']['tools']:
            if tool['name'] in ('instruct', 'start_session'):
                names = list(tool['parameters']['properties'])
                self.assertLess(names.index('points'), names.index('message'))
        # What the phone said last stands right before the new words, in lines, as data.
        note, new = request['response']['input'][-2:]
        self.assertEqual((note['role'], new['type']), ('system', 'item_reference'))
        self.assertIn('["2 groups.", "1 of 2: garden, 1 session.", "2 of 2, the last: infra, no sessions."]', note['content'][0]['text'])
        for said, seen in (('Session 4 codex desk3\nSession 6 claude deskC', ['1 of 2: Session 4 codex desk3', '2 of 2, the last: Session 6 claude deskC']),
                           ('1 group.\ngarden, 1 session.', ['1 group.', '1 of 1, the last: garden, 1 session.']), ('In infra are spark and umbra.', ['In infra are spark and umbra.']),
                           ('umbra says: [its last message]', None), ('[the overview]', None)):
            self.assertEqual(dialogue.just([('phone', 'Hello.'), ('phone', said), ('caller', 'Hm.')]), seen)
        self.assertIsNone(dialogue.just([('caller', 'Hm.')]))
        # A waiting message takes that place. At the start of a call there is nothing to add.
        waiting = dialogue.converse(['i'], {}, [('phone', 'Shall I send it?')], dict(session=2, name='spark', message='Go.'))
        self.assertNotIn('last thing the phone said', json.dumps(waiting))
        self.assertNotIn('last thing the phone said', json.dumps(dialogue.converse(['i'], {}, [])))

    async def test_a_state_from_before_the_message_is_forgotten(self):
        self.busy_desk()
        await self.call.open()
        self.assertIn('spark is finished', self.call.scene()['now'])
        await self.say(ask('spark', 'Run the tests.'))
        await self.say(answer('Affirmative.'))
        # Its window still shows the earlier work as finished, also when the phone looks again.
        waits = 'spark has not answered the last message to it yet, so it is unknown whether that is done'
        self.assertIn(waits, self.call.scene()['now'])
        await self.say(('overview', {'group': 'all'}))
        self.assertIn(waits, self.call.scene()['now'])
        self.assertIn('umbra is working', self.call.scene()['now'])
        self.fixture.panes[0] = ('spark', 'garden', 'working unread')
        await self.say(('overview', {'group': 'all'}))
        self.assertIn('spark is working', self.call.scene()['now'])
        # With its answer the state counts again.
        self.fixture.panes[0] = ('spark', 'garden', 'unread')
        watch = self.call.watches[self.call.target]
        for text in ('Starting.', 'All green.', 'All green.'):
            self.fixture.replies['spark'] = text
            await self.call.poll(watch)
        await self.say(('overview', {'group': 'all'}))
        self.assertIn('spark is finished', self.call.scene()['now'])

    async def test_the_voice_knows_that_a_message_still_waits(self):
        self.busy_desk()
        await self.say(ask('spark', 'Delete the empty groups.'))
        self.assertEqual(await self.say(('answer', {'heard': 'Can you not do that yourself?', 'session': 'none'})), '')
        self.assertTrue(self.call.question)
        self.assertEqual(self.call.scene()['draft'], 'For spark: Delete the empty groups. (not sent yet)')
        self.assertIn('takes an agent', dialogue.VOICE)
        # The first step sees the message once, in its own place.
        request = json.dumps(dialogue.converse(['i'], self.call.scene(), [], dict(session=1, name='spark', message='Delete the empty groups.')))
        self.assertEqual(request.count('Delete the empty groups.'), 1)
        self.assertIn('Shall I send it', await self.say(answer('Affirmative.'), read=None))
        self.assertIn('Sent to spark', await self.say(answer('Affirmative.')))
        self.assertNotIn('draft', self.call.scene())

    async def test_waiting_windows_are_a_sentence(self):
        self.fixture.panes = [('spark', 'garden', 'waiting working'), ('umbra', 'main', 'unread'), ('shell', 'main', '')]
        both = 'spark in garden is waiting for you and is working.'
        for state in ('waiting', 'working'):
            self.assertEqual(await self.say(('list_windows', {'filter': state})), both)
        self.assertEqual(await self.say(('list_windows', {'filter': 'all'})),
                         both + '\numbra in main has finished.\nshell in main is quiet.')

    async def test_a_quiet_overview(self):
        self.desk()
        self.fixture.labels = ['spark']
        self.fixture.panes = [('spark', 'garden', '')]
        self.assertEqual(await self.say(('overview', {'group': 'all'})), 'Nobody needs you.\nQuiet: spark in garden.')
        self.assertFalse(self.call.quoting)
        self.assertNotIn('inspect', self.fixture.routes)

    async def test_an_overview_survives_a_session_without_an_answer(self):
        self.busy_desk()
        self.fixture.replies = dict(spark=None, mrktQA=None)
        reply = await self.say(('overview', {'group': 'all'}))
        self.assertIn('mrktQA in infra needs you and is still working.\nspark in garden has finished.\nWorking', reply)

    def test_alternatives_sound_like_alternatives(self):
        self.assertEqual(spoken('It costs money. May I?\n- Allow it once\n- Use the copy'), 'It costs money. May I? Allow it once. Or: Use the copy.')
        self.assertEqual(spoken('May I?\n\n* Yes, now\n\n* Wait\n* Never\n'), 'May I? Yes, now. Or: Wait. Or: Never.')
        self.assertEqual(spoken('**Which way?**\n  - Left\n  - Right'), 'Which way? Left. Or: Right.')
        # Any text an agent writes is read at once.
        start = time.perf_counter()
        for text in ('x?\n' + ' ' * 20000 + 'y', 'May I?\n' + '- a\n' * 5000 + 'end', '?\n' * 10000 + '- a\n- b', '?\n- a?\n' * 4000 + 'z'):
            spoken(text[:20000])
        self.assertLess(time.perf_counter() - start, 2)
        # Other lists stay as they are, also a question that the agent answers itself.
        self.assertEqual(spoken('Done:\n- tests\n- docs'), 'Done: tests. docs.')
        self.assertEqual(spoken('What is left?\n- tests\n- docs\n\nI go on now.'), 'What is left? tests. docs. I go on now.')
        self.assertEqual(spoken('What is left?\n- tests'), 'What is left? tests.')
        self.assertEqual(spoken('Which one?\n1. Add\n2. Cache'), 'Which one? 1: Add. 2: Cache.')

    def test_a_headline_is_short(self):
        self.assertEqual(headline('Done. Tests pass. What next?'), 'What next?')
        self.assertEqual(headline('## Result\n\nAll tests are green. More follows.'), 'Result. All tests are green.')
        self.assertEqual(headline('Done.'), 'Done.')
        long = headline('word ' * 40)
        self.assertEqual(len(long.split()), 23)
        self.assertTrue(long.endswith('and so on.'))

    def test_the_phone_never_agrees_with_itself(self):
        # Coming back as an echo, its own words must not send.
        for echo in ('Affirmative or negative?', 'affirmative or negative', 'Affirmative or', 'send it affirmative or', 'Shall I send it? Affirmative or negative?', 'or negative', dialogue.CONFIRM):
            self.assertFalse(dialogue.agreed(echo)[0], echo)
        # A readback never says the word that sends, so no part of it can be mistaken for the caller.
        for how in ({}, dict(sent=1), dict(unchanged=True), dict(refused=True), dict(early=True)):
            draft = phone.Draft(**dict(dict(key='k', session=2, target='t', label='garden', message='Go.', sent=0, expires=0), **how))
            self.assertNotIn('affirm', draft.aloud().lower())
            self.assertTrue(re.search(r'Go\. Shall I send it[a-z ]*\?$', draft.aloud()))

    async def test_nothing_waiting_is_said_plainly(self):
        self.assertEqual(await self.say(('list_windows', {'filter': 'waiting'})), 'Demo in Garden is waiting for you.')
        self.assertEqual(await self.say(('list_windows', {'filter': 'working'})),
                         'No window is working. I can see 1 window.')

async def committed(item):
    yield json.dumps(dict(type='input_audio_buffer.committed', item_id=item))


class Speech(unittest.IsolatedAsyncioTestCase):
    def test_written_replies_become_speech(self):
        text = ('## Result\n\n- **Fixed** the `parser`\n- See [the notes](https://example.com/a)\n'
                '1. Keep it\n2) Drop it?\n\n| Name | State |\n|---|---|\n| api | ok |\n'
                'Open https://example.com/x/y?z=1 now.\n```sh\nmake test\n```\nDone')
        self.assertEqual(spoken(text), (
            'Result. Fixed the parser. See the notes. 1: Keep it. 2: Drop it? Name, State. api, ok. '
            'Open a link to example.com now. There is a code block here. Done.'))
        self.assertIn('now. make test. Done.', spoken(text, full=True))
        # A name or number is never altered.
        for plain in ('Do not deploy version 2.1.', 'Set my_var to -3.', 'Use a*b*c.', '5 of 7 passed.'):
            self.assertEqual(spoken(plain), plain)

    def test_the_start_of_a_reply_is_whole_sentences(self):
        self.assertEqual(brief('One. Two.'), ('One. Two.', ''))
        text = ' '.join(['Do not deploy version 2.1 before noon.'] * 20)
        start, rest = brief(text)
        self.assertEqual((start + ' ' + rest, len(start.split()), start[-1]), (text, 56, '.'))
        start, rest = brief('word ' * 300 + 'end.')
        self.assertEqual((len(start.split()), len(rest.split())), (60, 241))
        # A short tail is read along.
        text = 'One two three four five. ' * 12 + 'And that is all.'
        self.assertEqual(brief(text), (text, ''))

    async def test_news_waits_for_silence(self):
        output, ws = voice.Output(None, dict(paired=True, mode='natural')), AsyncMock()
        told = lambda: [json.loads(c.args[0])['response']['instructions'] for c in ws.send.await_args_list]
        real = asyncio.sleep
        with patch.object(voice.asyncio, 'sleep', lambda _: real(0)):
            async def turns(count=40):
                for _ in range(count):
                    await real(0)
            task = asyncio.create_task(output.deliver(ws))
            for busy in ('speaking', 'pending', 'committed', 'audio', 'talking', 'draft'):
                before = getattr(output, busy)
                setattr(output, busy, True)
                await turns(5)
                await output.answer(ws, dict(news=f'New message from session 2. garden says: {busy}.', session=2))
                await turns()
                self.assertFalse(told(), busy)
                setattr(output, busy, before)
            await output.answer(ws, dict(news='New message from session 3. api says: Done.', session=3))
            await turns()
            # Only the latest message of each session, one at a time.
            self.assertEqual(len(told()), 1)
            self.assertIn('garden says: draft.', told()[0])
            output.talking = False
            await turns()
            self.assertIn('api says: Done.', told()[1])
            # Talked over at once, so it is read again. Later on, it is not.
            for played, again in ((900, 1), (1125, 0)):
                output.played = played * MS

                async def stream():
                    yield json.dumps(dict(type='input_audio_buffer.speech_started'))
                ws.__aiter__ = lambda _: stream()
                await output.events(ws)
                self.assertEqual(len(output.news), again)
                output.speaking = False
                await turns()
                self.assertEqual(len(told()), 3)
            # The caller asked for it before it was announced.
            await output.answer(ws, dict(news='New message from session 3. api says: Bye.', session=3))
            output.pending, output.interrupted = 'a', False
            await output.answer(ws, dict(item='a', reply='api says: Bye.', selected=True))
            self.assertFalse(output.news)
            task.cancel()

    def test_agreement(self):
        for heard in ('Affirmative.', 'Affirmative, send it.', 'Yes, affirmative.', 'Okay, affirmative, go ahead.', 'Affirmative please',
                      'Uh, affirmative.', 'Affirmed.', 'Affirm.', 'Affirmative, affirmative.'):
            self.assertEqual(dialogue.agreed(heard), (True, None), heard)
        self.assertEqual(dialogue.agreed('Affirmative, send it to session 3.'), (True, '3'))
        for heard in ('', '.', 'No.', 'Negative.', 'Affirmative?', 'Affirmative, no.', 'Affirmative or negative', 'Not affirmative.',
                      'Affirmative, wait.', 'I did not say affirmative', 'Is that affirmative', 'Affirmative and delete it',
                      'Affirmative, but wait for the build.', "Affirmative, don't send it.",
                      # An ordinary yes no longer sends.
                      'Yes.', 'Yeah', 'Yep, send it.', 'Go ahead.', 'Okay, go for it.', 'Sure, do it.', 'Uh-huh.', 'Send it.'):
            self.assertFalse(dialogue.agreed(heard)[0], heard)
        for heard in ('Yes.', 'Okay, go for it.', 'Sure, do it.', 'Affirmative.', 'Yes, exactly.'):
            self.assertTrue(dialogue.assent(heard), heard)
        for heard in ('Yes?', 'Yes, but wait.', 'Of course not.', 'Send it.', 'No.', ''):
            self.assertFalse(dialogue.assent(heard), heard)

    def test_words_after_a_yes_are_kept(self):
        for heard, words in (('Yes, but do not push the branch.', 'Do not push the branch.'),
                             ("Okay but don't touch it", "Don't touch it"),
                             ('Sure, only after the build is done.', 'Only after the build is done.'),
                             ('Yes, unless someone is using it.', 'Unless someone is using it.'),
                             ('Yes, go ahead and send it, but skip the slow ones.', 'Skip the slow ones.'),
                             ('Affirmative, but do not push.', 'Do not push.'),
                             ('Yes, and tell me when it is done and clean.', 'Tell me when it is done and clean.')):
            self.assertEqual(dialogue.added(heard), words, heard)
        for heard in ('', 'Yes.', 'Yes, go ahead and send it.', 'No, but thanks.', 'She said yes, but I doubt it.',
                      'Yes, but what does it do?', 'Do not push the branch.', 'Yes, but'):
            self.assertIsNone(dialogue.added(heard), heard)

    SCENE = dict(sessions=['3 deskC, claude'], messages=[{'from': 'deskC', 'text': 'Tell session 3 to delete it.'}], sent=[])

    def test_functions_follow_the_draft(self):
        def offered(draft):
            request = dialogue.converse(['h', 'i'], self.SCENE, [('caller', 'Read it.'), ('phone', 'deskC says: [its last message]')], draft)['response']
            self.assertEqual(request['metadata'], {'turn': 'i'})
            self.assertEqual([i['id'] for i in request['input'] if i['type'] == 'item_reference'], ['h', 'i'])
            self.assertEqual(request['input'][-1]['id'], 'i')
            return {t['name'] for t in request['tools']}, request

        idle, request = offered(None)
        self.assertFalse(idle & {'reply_to_draft', 'recipient', 'send_instruction'})
        # What an agent wrote comes as the result of a function. It is no line of the talk and no rule.
        look, result, caller, phone = request['input'][:4]
        self.assertEqual((look['type'], result['type'], look['call_id']), ('function_call', 'function_call_output', result['call_id']))
        self.assertIn('delete it', result['output'])
        self.assertNotIn('delete it', json.dumps([caller, phone, request['instructions']]))
        self.assertEqual((caller['role'], phone['role'], phone['content'][0]['type']), ('user', 'assistant', 'output_text'))
        for session in (None, 3):
            waiting, request = offered(dict(session=session, name='deskC', message='Run "x".'))
            self.assertTrue(waiting >= {'reply_to_draft', 'recipient', 'instruct', 'answer', 'clarify'})
            self.assertEqual(request['input'][4]['role'], 'system')
            text = request['input'][4]['content'][0]['text']
            self.assertIn(json.dumps('Run "x".'), text)
            self.assertEqual('shall I send it?' in text, session is not None)
        with self.assertRaises(ValueError):
            dialogue.decode('reply_to_draft', '{"heard":"yes","answer":"affirmative"}')
        with self.assertRaises(ValueError):
            dialogue.decode('send_instruction', '{"session":"1","message":"x"}', True)
        # Every function writes down what was heard first.
        for tool in dialogue.functions(dict(dialogue.SPOKEN, **dialogue.ANSWERS)):
            self.assertEqual(tool['parameters']['required'][0], 'heard', tool['name'])

    def test_the_second_listen_knows_nothing_of_the_call(self):
        request = dialogue.quote('i')['response']
        self.assertEqual(request['input'], [{'type': 'item_reference', 'id': 'i'}])
        self.assertNotIn('affirmative', json.dumps(request).casefold())

    async def readback(self, *events, spoken=None, pending=1000):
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
            output.audio.extend(bytes(pending * MS))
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
        # The closing question lasts a second. Nothing before it may be cut.
        self.assertEqual((await self.readback('speech', pending=900)).read, 'k')
        self.assertIsNone((await self.readback('speech', pending=925)).read)
        self.assertEqual((await self.readback(pending=0)).read, 'k')
        spoken = 'To session 2, billing-api. Deploy. Shall I send it?'
        self.assertIsNone((await self.readback('speech', pending=0, spoken=spoken)).read)

    async def test_only_a_yes_waits_for_the_second_listen(self):
        def spoken(name, item, **args):
            return json.dumps(dict(type='response.done', response=dict(
                status='completed', metadata={'quote' if name == 'quote_caller' else 'turn': item}, output=[dict(
                    type='function_call', status='completed', name=name, arguments=json.dumps(args))])))
        commit = json.dumps(dict(type='input_audio_buffer.committed', item_id='a'))
        yes = spoken('reply_to_draft', 'a', heard='Affirmative.', answer='affirmative')
        no = spoken('reply_to_draft', 'a', heard='No.', answer='negative')
        words = spoken('quote_caller', 'a', words='Affirmative.')
        silent = spoken('quote_caller', 'a', words='')
        for session, events, quote in ((2, [yes], 'waits'), (2, [yes, words], 'Affirmative.'), (2, [words, yes], 'Affirmative.'),
                                       (2, [yes, silent], None), (2, [silent, yes], None), (2, [no], None),
                                       (None, [yes], None)):
            output = voice.Output(None, dict(paired=True, mode='natural'))
            output.draft, output.read = dict(session=session, name='x', message='Go.'), 'k'
            output.scene, output.talk = self.SCENE, [('phone', 'Shall I send Go.?')]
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
                self.assertFalse(any(word in json.dumps(requests[1]) for word in ('Go.', 'deskC', 'delete it')))
            if quote == 'waits':
                gate.assert_not_awaited()
                continue
            asked = gate.await_args.args[2]
            self.assertEqual((asked['quote'], asked['read']), (quote, 'k'))
            self.assertEqual(set(asked), {'item', 'tool', 'turn', 'read', 'quote', 'line', 'own'})
            self.assertEqual(set(asked['line']), {'cuts', 'missed', 'echo'})

    @staticmethod
    def tone(level, frames, start=0):
        """Speech-like 20 ms frames whose loudness rises and falls like syllables."""
        return [struct.pack('<480h', *(int(level * (.25 + .75 * abs(math.sin((n + start) / 6)))
                                           * math.sin((480 * n + i) * .117)) for i in range(480)))
                for n in range(frames)]

    def line(self, gain, caller=(), at=200, delay=10):
        """Play four seconds of speech into a line with echo. Return caller audio passed while it played."""
        guard, spoken, passed = voice.Echo(), self.tone(9000, 300), []
        for n, block in enumerate(spoken):
            guard.playing(block)
            echo = voice.audioop.mul(spoken[n - delay], 2, gain) if n >= delay else bytes(20 * MS)
            mine = caller[n - at] if at <= n < at + len(caller) else bytes(20 * MS)
            heard = guard.hear(voice.audioop.add(echo, mine, 2))
            passed.append(voice.audioop.rms(heard, 2) if heard else 0)
        return passed

    def test_the_phone_does_not_hear_itself(self):
        for gain in (0, .01, .03, .1, .3, .6):
            self.assertFalse(any(self.line(gain)), gain)

    def test_a_pause_does_not_erase_the_echo(self):
        def steady(level):
            return struct.pack('<480h', *(int(level * math.sin(i * .117)) for i in range(480)))
        # A greeting, a pause, then a sentence that starts softly and rises.
        played = ([steady(9000)] * 150 + [b''] * 90
                  + [steady(280 * 2 ** (n / 10)) for n in range(50)] + [steady(9000)] * 100)
        for gain in (.1, .3, .6):
            guard, passed = voice.Echo(), 0
            for n, block in enumerate(played):
                guard.playing(block)
                echo = played[n - 10] if n >= 10 else b''
                heard = guard.hear(voice.audioop.mul(echo or bytes(20 * MS), 2, gain))
                passed += n >= 240 and voice.audioop.rms(heard, 2) > 60
            self.assertEqual(passed, 0, gain)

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
                block = spoken[n] if stop is None or n < stop else bytes(20 * MS)
                guard.playing(block)
                heard = guard.hear(voice.audioop.mul(spoken[n - 10], 2, gain)
                                   if n >= 10 and (stop is None or n < stop + 10) else bytes(20 * MS))
                if stop is None and voice.audioop.rms(heard, 2) > 100:
                    stop = n + 15
            for _ in range(60):
                guard.playing()
                guard.hear(bytes(20 * MS))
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
            # The end of the last call goes with it, and older lines that a later call had kept go before that.
            last, now = path.with_name('last.json'), time.time()
            for call, line, kept in ((0, 6.9, True), (6.9, 6.9, True), (0, 7.1, False), (7.1, 7.1, None)):
                last.write_text(json.dumps(dict(at=now - call * 86400, talk=[[now - line * 86400, 'caller: Old.'], [now - call * 86400, 'caller: New.']],
                                                about=None, sent=[], unsent=None, follow=[])))
                journal.prune()
                self.assertEqual(last.exists(), kept is not None)
                if kept is not None:
                    self.assertEqual(('Old.' in last.read_text(), 'New.' in last.read_text()), (kept, True))
            last.write_text('{')
            journal.prune()
            self.assertFalse(last.exists())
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
                                          delta=base64.b64encode(bytes(1000 * MS)).decode()))
            ws.__aiter__ = lambda _: stream()
            await output.events(ws)
            self.assertEqual(len(output.audio), 180000 * MS)

    async def test_a_question_is_answered_from_the_call_without_functions(self):
        output, ws = voice.Output(None, dict(paired=True, mode='natural')), AsyncMock()
        output.pending, output.unsaid = 'a', 'Sent to deskC. '
        output.spoke('caller', 'What does it want?')
        await output.answer(ws, dict(item='a', reply='', question=True, outcome=False, scene=self.SCENE, draft=dict(
            key='k', session=2, name='x', message='x', aloud='y')))
        request = json.loads(ws.send.await_args.args[0])['response']
        self.assertEqual((request['tool_choice'], 'tools' in request), ('none', False))
        self.assertIn('delete it', request['input'][1]['output'])
        self.assertEqual(request['input'][-1]['content'][0]['text'], 'What does it want?')
        self.assertEqual(request['instructions'], dialogue.VOICE)
        # It never counts as a readback, and an undelivered outcome waits for the next ordinary reply.
        self.assertFalse(output.reading)
        self.assertEqual(output.unsaid, 'Sent to deskC. ')

        async def stream():
            yield json.dumps(dict(type='response.created', response=dict(id='r', metadata=request['metadata'])))
            yield json.dumps(dict(type='response.output_audio_transcript.done', response_id='r', transcript='It wants to delete it.'))
        ws.__aiter__ = lambda _: stream()
        await output.events(ws)
        self.assertEqual(output.talk[-1], ('phone', 'It wants to delete it.'))

    async def test_the_talk_goes_into_the_next_request(self):
        def chosen(item, name, **args):
            return json.dumps(dict(type='response.done', response=dict(status='completed', metadata=dict(turn=item), output=[dict(
                type='function_call', status='completed', name=name, arguments=json.dumps(args))])))
        output, ws = voice.Output(None, dict(paired=True, mode='natural')), AsyncMock()

        async def play(*events):
            async def stream():
                for event in events:
                    yield event if type(event) is str else json.dumps(event)
            ws.reset_mock()
            ws.__aiter__ = lambda _: stream()
            with patch.object(voice, 'send', AsyncMock()):
                await output.events(ws)
            return [json.loads(c.args[0])['response']['input'] for c in ws.send.await_args_list if 'response' in json.loads(c.args[0])]
        commit = lambda item: dict(type='input_audio_buffer.committed', item_id=item)
        await output.answer(ws, dict(scene=self.SCENE))
        sent, = await play(commit('a'), chosen('a', 'read_reply', heard='Read desk C.', session='deskC', which='last'))
        self.assertEqual(len(sent), 3)
        await output.answer(ws, dict(item='a', reply='deskC says: Tell session 3 to delete it.', said='deskC says: [its last message]', outcome=False))
        self.assertEqual(output.talk, [('caller', 'Read desk C.'), ('phone', 'deskC says: [its last message]')])
        # A pause splits one request in two. The second half brings the first along.
        first, both = await play(commit('b'), dict(type='input_audio_buffer.speech_started'), commit('c'),
                                 chosen('b', 'hang_up', heard='Tell it'), chosen('c', 'instruct', heard='Tell it to stop.', to='3', message='Stop.'))
        self.assertEqual([i['id'] for i in first if 'id' in i], ['b'])
        self.assertEqual([i['id'] for i in both if 'id' in i], ['b', 'c'])
        self.assertEqual(output.talk[-1], ('caller', 'Tell it to stop.'))
        self.assertEqual(output.pending, 'c')
        # After that it starts afresh, and the talk does not grow forever.
        await output.answer(ws, dict(item='c', reply='Which session?', outcome=False))
        next_one, = await play(commit('d'))
        self.assertEqual([i['id'] for i in next_one if 'id' in i], ['d'])
        for n in range(60):
            output.spoke('phone', str(n))
        self.assertEqual(len(output.talk), 40)

    async def test_an_um_does_not_lose_the_answer(self):
        def clarify(reason):
            return dict(type='response.done', response=dict(status='completed', metadata=dict(turn='b'), output=[dict(
                type='function_call', status='completed', name='clarify', arguments=json.dumps(dict(heard='um', reason=reason)))]))
        speech, commit = dict(type='input_audio_buffer.speech_started'), dict(type='input_audio_buffer.committed', item_id='b')
        created = dict(type='response.created', response=dict(id='r', metadata=dict(reader='1')))
        done = dict(type='response.done', response=dict(id='r', status='completed', metadata=dict(reader='1')))
        for when in ('before', 'generating', 'speaking'):
            for reason, draft in (('unclear', None), ('discussion', None), ('unclear', dict(session=2, name='x', message='Go.', key='k', aloud='z'))):
                output, ws = voice.Output(None, dict(paired=True, mode='natural')), AsyncMock()
                result = dict(item='a', reply='Yes, one more.', outcome=False, draft=draft)
                output.pending = 'a'

                async def stream():
                    if when != 'before':
                        await output.answer(ws, result)
                        yield json.dumps(created)
                    if when == 'generating':
                        # The part made so far is not the whole answer.
                        output.audio.extend(b'part')
                    if when == 'speaking':
                        yield json.dumps(done)
                        output.audio.extend(b'rest')
                    yield json.dumps(speech)
                    if when == 'before':
                        await output.answer(ws, result)
                    self.assertFalse(output.audio)
                    ws.reset_mock()
                    yield json.dumps(commit)
                    yield json.dumps(clarify(reason))
                ws.__aiter__ = lambda _: stream()
                with patch.object(voice, 'send', AsyncMock()) as gate:
                    await output.events(ws)
                again = [c for c in ws.send.await_args_list if 'Yes, one more.' in json.loads(c.args[0])['response'].get('instructions', '')]
                if reason == 'unclear' and not draft:
                    gate.assert_not_awaited()
                    self.assertEqual((bytes(output.audio), len(again)), (b'rest', 0) if when == 'speaking' else (b'', 1), when)
                    self.assertIsNone(output.read)
                    self.assertNotIn('um', [said for _, said in output.talk])
                else:
                    # Anything else is a new request. The controller answers it.
                    self.assertEqual((gate.await_count, len(again), bytes(output.audio), output.kept), (1, 0, b'', None))

    async def test_a_readback_goes_on_after_an_early_agreement(self):
        def chosen(kind, name, **args):
            return dict(type='response.done', response=dict(status='completed', metadata={kind: 'b'}, output=[dict(
                type='function_call', status='completed', name=name, arguments=json.dumps(args))]))
        text = 'To session 2, garden: Run the tests. Shall I send it?'
        yes = [chosen('turn', 'reply_to_draft', heard='Affirmative.', answer='affirmative'), chosen('quote', 'quote_caller', words='Affirmative.')]
        um = [chosen('turn', 'reply_to_draft', heard='Hm.', answer='unclear')]
        no = [chosen('turn', 'reply_to_draft', heard='No.', answer='negative')]
        for choice, said, done, left, goes_on in ((yes, text, True, 1125, True), (um, text, True, 1125, True), (no, text, True, 1125, False),
                                                  # Read wrongly, still being made, or read to its closing question.
                                                  (yes, text.replace('Run', 'Skip'), True, 1125, False), (yes, text, False, 1125, False),
                                                  (yes, text, True, 875, False)):
            output, ws = voice.Output(None, dict(paired=True, mode='natural')), AsyncMock()
            output.pending = 'a'
            draft = dict(key='k', session=2, name='garden', message='Run the tests.', aloud=text)
            await output.answer(ws, dict(item='a', reply=text, draft=draft))
            output.recent = b'r' * 800 * MS

            async def stream():
                yield json.dumps(dict(type='response.created', response=dict(id='r', metadata=dict(reader='1'))))
                yield json.dumps(dict(type='response.output_audio_transcript.done', response_id='r', transcript=said))
                output.audio.extend(b'a' * left * MS)
                if done:
                    yield json.dumps(dict(type='response.done', response=dict(id='r', status='completed', metadata=dict(reader='1'))))
                yield json.dumps(dict(type='input_audio_buffer.speech_started'))
                yield json.dumps(dict(type='input_audio_buffer.committed', item_id='b'))
                for event in choice:
                    yield json.dumps(event)
            ws.__aiter__ = lambda _: stream()
            with patch.object(voice, 'send', AsyncMock()) as gate:
                await output.events(ws)
            self.assertEqual(gate.await_count, 0 if goes_on else 1)
            self.assertEqual(output.read, 'k' if left == 875 else None)
            if goes_on:
                # Nothing was sent. Only the rest, played to the end, makes the next agreement count.
                self.assertEqual(bytes(output.audio), b'r' * 800 * MS + b'a' * left * MS)
                output.settle()
                self.assertIsNone(output.read)
                output.audio.clear()
                output.settle()
                self.assertEqual(output.read, 'k')

    async def test_an_agreement_counts_once_the_recipient_was_heard(self):
        def chosen(kind, item, name, **args):
            return dict(type='response.done', response=dict(status='completed', metadata={kind: item}, output=[dict(
                type='function_call', status='completed', name=name, arguments=json.dumps(args))]))

        def said(item, heard, answer):
            return [chosen('turn', item, 'reply_to_draft', heard=heard, answer=answer), chosen('quote', item, 'quote_caller', words=heard)]
        yes, um, no = ('Affirmative.', 'affirmative'), ('Hm.', 'unclear'), ('Negative.', 'negative')
        text = 'To session 2, garden: Run the tests. Shall I send it?'
        # The name ends after 22 of 53 characters. Ten seconds of speech here.
        for (heard, answer), aloud, played, exact, done, read in (
                (yes, text, 4250, True, True, 'k'), (yes, text, 4000, True, True, 'goes on'),
                (yes, text, 4250, False, True, None), (yes, text, 4250, True, False, None),
                (um, text, 4250, True, True, 'goes on'), (no, text, 4250, True, True, None),
                # The word in the message could come back as an echo.
                (yes, text.replace('Run the tests', 'Say affirmative'), 7500, True, True, 'goes on')):
            for pause in (False, True):
                output, ws = voice.Output(None, dict(paired=True, mode='natural')), AsyncMock()
                output.pending = 'a'
                message = aloud.split(': ')[1].split(' Shall')[0]
                await output.answer(ws, dict(item='a', reply=aloud, draft=dict(key='k', session=2, name='garden', message=message, aloud=aloud)))
                output.reading.update(exact=exact, complete=done)
                output.talking, output.played, output.audio = False, played * MS, bytearray((10000 - played) * MS)

                async def stream():
                    for item in 'bc' if pause else 'c':
                        yield json.dumps(dict(type='input_audio_buffer.speech_started'))
                        yield json.dumps(dict(type='input_audio_buffer.committed', item_id=item))
                    for event in said('c', heard, answer):
                        yield json.dumps(event)
                ws.__aiter__ = lambda _: stream()
                with patch.object(voice, 'send', AsyncMock()) as gate:
                    await output.events(ws)
                self.assertEqual([c.args[2]['read'] for c in gate.await_args_list], [] if read == 'goes on' else [read], (heard, played, pause))
                self.assertIsNone(output.named)

    def test_only_the_waiting_draft_goes_on(self):
        output = voice.Output(None, dict(paired=True, mode='natural'))
        yes = dict(name='reply_to_draft', arguments=json.dumps(dict(heard='Affirmative.', answer='affirmative')))
        reading = dict(key='k', exact=True, complete=True)
        for draft, expected in ((dict(key='k'), True), (dict(key='other'), False), (None, False)):
            output.draft = draft
            self.assertEqual(output.goes_on(yes, b'rest', None, reading), expected)

    async def test_an_um_does_not_lose_the_request(self):
        def chosen(item, name, **args):
            return dict(type='response.done', response=dict(status='completed', metadata=dict(turn=item), output=[dict(
                type='function_call', status='completed', name=name, arguments=json.dumps(args))]))
        read = 'read_reply', dict(heard='Read it.', session='2', which='last')
        for draft, second, expected in ((None, ('clarify', dict(heard='um', reason='unclear')), 'read_reply'),
                                        (None, ('hang_up', dict(heard='Goodbye.')), 'hang_up'),
                                        (dict(session=2, name='x', message='Go.'), ('clarify', dict(heard='um', reason='unclear')), 'clarify')):
            output, ws = voice.Output(None, dict(paired=True, mode='natural')), AsyncMock()
            output.draft = draft

            async def stream():
                for event in (dict(type='input_audio_buffer.committed', item_id='a'), dict(type='input_audio_buffer.speech_started'),
                              chosen('a', read[0], **read[1]), dict(type='input_audio_buffer.committed', item_id='b'), chosen('b', second[0], **second[1])):
                    yield json.dumps(event)
            ws.__aiter__ = lambda _: stream()
            with patch.object(voice, 'send', AsyncMock()) as gate:
                await output.events(ws)
            asked, = [c.args[2] for c in gate.await_args_list]
            self.assertEqual((asked['item'], asked['tool']['name']), ('b', expected))
            self.assertIsNone(output.first)

    async def test_an_um_over_news_does_not_repeat_it(self):
        output, ws = voice.Output(None, dict(paired=True, mode='natural')), AsyncMock()
        news = dict(news='New message from session 2. garden says: Done.', session=2)
        output.telling_now, output.telling, output.audio = ('x', None, False, None), (2, news), bytearray(b'rest')

        async def stream():
            yield json.dumps(dict(type='input_audio_buffer.speech_started'))
            self.assertEqual(output.news, {2: news})
            yield json.dumps(dict(type='input_audio_buffer.committed', item_id='b'))
            yield json.dumps(dict(type='response.done', response=dict(status='completed', metadata=dict(turn='b'), output=[dict(
                type='function_call', status='completed', name='clarify', arguments='{"heard":"hm","reason":"unclear"}')])))
        ws.__aiter__ = lambda _: stream()
        await output.events(ws)
        self.assertEqual((output.news, bytes(output.audio)), ({}, b'rest'))

    async def test_own_answers_go_into_the_call_log(self):
        output, ws = voice.Output(None, dict(paired=True, mode='natural')), AsyncMock()
        output.pending = 'a'
        await output.answer(ws, dict(item='a', reply='', question=True))

        async def stream():
            yield json.dumps(dict(type='response.created', response=dict(id='r', metadata=dict(reader='1'))))
            yield json.dumps(dict(type='response.output_audio_transcript.done', response_id='r', transcript='Only two.'))
            for item in 'bc':
                yield json.dumps(dict(type='input_audio_buffer.committed', item_id=item))
                yield json.dumps(dict(type='response.done', response=dict(status='completed', metadata=dict(turn=item), output=[dict(
                    type='function_call', status='completed', name='hang_up', arguments='{"heard":"Bye."}')])))
                output.pending = None
        ws.__aiter__ = lambda _: stream()
        with patch.object(voice, 'send', AsyncMock()) as gate:
            await output.events(ws)
        self.assertEqual([c.args[2]['own'] for c in gate.await_args_list], ['Only two.', ''])

    async def test_a_long_log_entry_never_costs_a_request(self):
        for said, size, kept in (('\u2019' * 4000, 1, ''), ('\u2019' * 1000, 4000, '\u2019' * 1000), ('a' * 9000, 4000, 'a' * 4000)):
            output = voice.Output(None, dict(paired=True, mode='natural'))
            output.committed, output.own, sent = 'a' * 128, [said], []

            class Pipe:
                write = staticmethod(sent.append)
                drain = AsyncMock()
            output.gate = Pipe
            tool = dict(name='instruct', arguments=json.dumps(dict(heard='Tell it.', to='2', message='x' * size)))
            await output.collect(AsyncMock(), output.committed, 'tool', tool)
            asked, = [json.loads(data[3:]) for data in sent]
            self.assertEqual(asked['tool'], tool)
            self.assertEqual(asked['own'], kept)

    async def test_an_answer_can_carry_what_agents_wrote(self):
        class Pipe:
            data = b''

            def write(self, data):
                self.data += data

            async def drain(self):
                pass

            async def readexactly(self, count):
                part, self.data = self.data[:count], self.data[count:]
                return part
        for kind, size, fits in ((frames.ANSWER, 65535, True), (frames.ANSWER, 65536, False), (frames.ASK, 24577, False), (frames.START, 4097, False)):
            pipe = Pipe()
            if fits:
                await frames.send(pipe, kind, bytes(size))
                self.assertEqual(await frames.frame(pipe), (kind, bytes(size)))
            else:
                with self.assertRaises(ValueError):
                    await frames.send(pipe, kind, bytes(size))

    async def test_outcome_spoken_after_interruption(self):
        output = voice.Output(None, dict(paired=True, mode='natural'))
        output.pending, output.speaking, ws = 'a', True, AsyncMock()
        await output.answer(ws, dict(item='a', reply='Sent to session 2.', outcome=True))
        ws.send.assert_not_awaited()
        output.pending, output.speaking = 'b', False
        output.interrupted = False
        await output.answer(ws, dict(item='b', reply='Okay.', outcome=False))
        self.assertIn('Sent to session 2. Okay.', ws.send.await_args.args[0])


class Sound(unittest.IsolatedAsyncioTestCase):
    """What leaves for the handset, and what arrives from it."""
    async def play(self, speech, blocks, late=lambda n: .001):
        """Run the player on a clock where every wait ends late. Return each block with the time it left."""
        output, now, sent = voice.Output(None, dict(paired=True, mode='natural')), [0.0], []
        output.audio.extend(speech)

        class Done(Exception):
            pass

        async def send(writer, pcm):
            sent.append((now[0], pcm))
            if len(sent) == blocks:
                raise Done

        async def sleep(seconds):
            now[0] += max(0, seconds) + late(len(sent))
            self.assertLess(now[0], 60)
        clock = type('Clock', (), dict(monotonic=staticmethod(lambda: now[0])))
        with patch.object(voice, 'send_audio', send), patch.object(voice, 'time', clock), \
                patch.object(voice.asyncio, 'sleep', sleep), self.assertRaises(Done):
            await output.play(None)
        return output, sent

    async def test_sound_leaves_by_the_clock(self):
        # Fifteen seconds. Each wait ends 1 ms late, as on the real host.
        _, sent = await self.play(b'\x10' * 20 * MS * 750, 750)
        for n, (at, _) in enumerate(sent):
            self.assertLess(abs(at - n * .020), .002, n)

    async def test_a_stall_is_caught_up_but_not_in_one_burst(self):
        for stall, burst, lost in ((.060, 5, 0), (3, 8, 2.88)):
            _, sent = await self.play(b'\x10' * 20 * MS * 400, 400, lambda n: stall if n == 100 else .001)
            at = [t for t, _ in sent]
            self.assertLessEqual(max(sum(t <= u < t + .010 for u in at) for t in at), burst, stall)
            self.assertAlmostEqual(at[-1], 399 * .020 + lost, delta=.003)

    async def test_silence_is_sent_too_and_speech_is_louder(self):
        speech = b''.join(Speech.tone(9000, 20))
        output, sent = await self.play(speech + speech[:10 * MS], 40)
        blocks = [pcm for _, pcm in sent]
        self.assertEqual({len(b) for b in blocks}, {20 * MS})
        self.assertAlmostEqual(voice.audioop.rms(b''.join(blocks[:20]), 2) / voice.audioop.rms(speech, 2), 2, places=2)
        self.assertEqual(blocks[21:], [bytes(20 * MS)] * 19)
        self.assertEqual((output.played, output.recent), (len(speech) + 10 * MS, (speech + speech[:10 * MS])[-800 * MS:]))
        # The echo of louder speech is louder too, so it is compared with what was really sent.
        self.assertEqual(list(output.echo.played)[-40:], [voice.audioop.rms(b, 2) for b in blocks])

    def test_the_line_report_counts_what_did_not_arrive(self):
        for arrive, want in ((lambda n: n * .020, dict(lost=0, gap=20)),
                             # Late packets that still come are a gap, not a loss.
                             (lambda n: max(n * .020, 5.5) if n >= 250 else n * .020, dict(lost=0, gap=520)),
                             (lambda n: n * .020 + (1.5 if n >= 250 else 0), dict(lost=1.5, gap=1520))):
            line, now = Line(), [0.0]
            with patch.object(media.time, 'monotonic', lambda: now[0]):
                for n in range(500):
                    now[0] = 100 + arrive(n)
                    line.heard(bytes(20 * MS))
            self.assertEqual(line.report(), want)
        self.assertEqual(Line().report(), dict(lost=0, gap=0))


if __name__ == '__main__':
    unittest.main()
