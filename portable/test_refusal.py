"""Synthetic phone, paired relay and owner. No native broker or agent."""
import asyncio
from unittest.mock import patch

import owner
import phone
import test_natural
from test_natural import answer, ask


PRESSURE = 'OWNER_HOST_RESOURCE_PRESSURE'
MESSAGE = 'Run the tests.'


class Refusals(test_natural.Drafts):
    locals().update({name: None for name in dir(test_natural.Drafts) if name.startswith('test_')})

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.enterContext(patch.object(phone, 'RETRY_DELAYS', (0, 0)))
        self.forwards, self.lookups, self.sends = [], [], []
        self.errors = [owner.BrokerRefusal(PRESSURE)]
        self.receipt = None
        self.change_turn = False
        self.agent.rpc = self.rpc
        self.request = self.channel.request
        self.channel.request = self.observe

    async def rpc(self, route, body=None):
        if route == 'forward':
            self.forwards.append(body)
            if self.errors:
                raise self.errors.pop(0)
        if route == 'result':
            self.lookups.append(body)
            if self.receipt:
                return dict(operationId=body['operationId'], completed=False, state=self.receipt)
            return None
        result = await self.fixture.rpc(route, body)
        if self.change_turn and self.forwards:
            # The next inspection and preparation agree with each other, but not with the first plan.
            if route == 'inspect':
                result['activeTurnId'] = 'another'
            if route == 'prepare':
                result['request']['expectedTurnId'] = 'another'
                result['planHash'] = '4' * 64
        return result

    async def observe(self, data, live):
        reply = await self.request(data, live)
        if data['action'] == 'send':
            self.sends.append((dict(data), dict(reply)))
        return reply

    async def confirm(self):
        self.assertIn('Shall I send it?', await self.say(ask('2', MESSAGE)))
        self.assertFalse(self.forwards)
        return await self.say(answer('Affirmative.'))

    def deliveries(self):
        return self.ledger.db.execute('SELECT operation, state FROM delivery').fetchall()

    async def test_one_agreement_one_operation_and_one_delivery_after_pressure(self):
        self.assertIn('Sent to billing-api', await self.confirm())
        (first, refusal), (retry, _) = self.sends
        plan = '3' * 64
        self.assertEqual(refusal, dict(state='refused', reason=PRESSURE, retryPlan=plan))
        self.assertEqual(retry, dict(first, retryPlan=plan))
        self.assertEqual(self.lookups, [dict(operationId=first['operation'], planHash=plan)])
        self.assertEqual(self.forwards, [self.forwards[0]] * 2)
        self.assertEqual(self.fixture.sent, [MESSAGE])
        self.assertEqual(self.deliveries(), [(first['operation'], 'accepted')])
        self.assertEqual(self.call.refusals, [PRESSURE])

    async def test_three_refusals_leave_a_draft_requiring_fresh_readback(self):
        self.errors *= 3
        await self.say(ask('2', MESSAGE))
        original = self.call.draft.key
        self.assertIn('Nothing was sent. The host is too busy.', await self.say(answer('Affirmative.')))
        self.assertEqual(self.call.refusals, [PRESSURE] * 3)
        self.assertEqual(self.forwards, [self.forwards[0]] * 3)
        self.assertEqual(self.lookups, [self.lookups[0]] * 3)
        self.assertEqual(self.deliveries(), [])
        self.assertNotEqual(self.call.draft.key, original)
        await self.say(answer('Affirmative.'), read=original)
        self.assertEqual(len(self.sends), 3)
        self.assertFalse(self.fixture.sent)

    async def test_a_lost_reply_without_a_receipt_stays_uncertain(self):
        self.errors = [TimeoutError()]
        self.assertIn('uncertain', await self.confirm())
        self.assertEqual(len(self.lookups), 1)
        self.assertEqual(len(self.forwards), 1)
        self.assertIsNone(self.call.draft)
        self.assertEqual(self.deliveries(), [(self.sends[0][0]['operation'], 'outcome_unknown')])

    async def test_a_lost_reply_on_retry_stops_even_with_an_attempt_left(self):
        self.fixture.uncertain = True  # The second forward delivers, but its answer is lost.
        self.assertIn('uncertain', await self.confirm())
        self.assertEqual(self.call.refusals, [PRESSURE])
        self.assertEqual(len(self.forwards), 2)
        self.assertEqual(self.fixture.sent, [MESSAGE])
        self.assertEqual(self.deliveries(), [(self.sends[0][0]['operation'], 'outcome_unknown')])
        self.assertIn('may already have that', await self.say(ask('2', MESSAGE)))
        self.assertIsNone(self.call.draft)

    async def test_pressure_before_a_plan_exists_does_not_retry(self):
        async def unprepared(route, body=None):
            if route == 'prepare':
                raise owner.BrokerRefusal(PRESSURE)
            return await self.rpc(route, body)

        self.agent.rpc = unprepared
        self.assertIn('Nothing was sent', await self.confirm())
        self.assertEqual([r for _, r in self.sends], [dict(state='refused', reason=PRESSURE)])
        self.assertFalse(self.forwards)
        self.assertEqual(self.deliveries(), [])

    async def test_existing_receipt_prevents_retry_even_for_pressure(self):
        self.receipt = 'accepted'
        self.assertIn('Sent to billing-api', await self.confirm())
        self.assertEqual(len(self.forwards), 1)
        self.assertEqual(self.deliveries(), [(self.sends[0][0]['operation'], 'accepted')])

    async def test_changed_turn_stops_before_a_second_forward(self):
        self.change_turn = True
        self.assertIn('Nothing was sent', await self.confirm())
        self.assertEqual(self.fixture.routes.count('prepare'), 2)
        self.assertEqual(self.call.refusals, [PRESSURE, 'PLAN_CHANGED'])
        self.assertEqual(len(self.forwards), 1)
        self.assertFalse(self.fixture.sent)

    async def test_other_broker_refusal_does_not_retry(self):
        self.errors = [owner.BrokerRefusal('OWNER_HOST_DISK_PRESSURE')]
        self.assertIn('Nothing was sent. The host is low on disk space.', await self.confirm())
        self.assertEqual(self.call.refusals, ['OWNER_HOST_DISK_PRESSURE'])
        self.assertEqual(len(self.forwards), 1)
        self.assertFalse(self.fixture.sent)

    async def test_command_without_readback_does_not_retry(self):
        # Like broker_test.Local, a command-only adapter has no relay writer.
        from types import SimpleNamespace
        self.call.channel = SimpleNamespace(request=self.channel.request)
        self.assertIn('Nothing was sent', await self.call.respond('cmd', 'Tell session two: Run the tests.'))
        self.assertEqual(len(self.forwards), 1)
        self.assertFalse(self.fixture.sent)

    async def interrupt(self, stop):
        async def change(data, live):
            reply = await self.observe(data, live)
            if reply.get('reason') == PRESSURE:
                await stop()
            return reply
        self.channel.request = change
        await self.confirm()
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(len(self.forwards), 1)
        self.assertFalse(self.fixture.sent)

    async def test_hangup_stops_retry(self):
        async def hangup():
            self.active = False
        await self.interrupt(hangup)

    async def test_lock_stops_retry(self):
        async def lock():
            self.ledger.stop()
        await self.interrupt(lock)

    async def test_cancellation_between_attempts_keeps_only_the_unsent_wording(self):
        async def cancel(data, live):
            reply = await self.observe(data, live)
            if reply.get('reason') == PRESSURE:
                # Cancellation reaches dispatch at its next await, while no forward is in flight.
                asyncio.current_task().cancel()
            return reply

        self.channel.request = cancel
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.create_task(self.confirm())
        self.assertEqual(len(self.forwards), 1)
        self.assertFalse(self.fixture.sent)
        self.assertEqual(self.deliveries(), [])
        self.assertFalse(self.call.sent)
        self.assertEqual(self.call.unsent_at_goodbye, dict(
            to='billing-api', message=MESSAGE, note='Your last message for billing-api was not sent.'))

    async def test_reconnected_relay_cannot_inherit_a_retry(self):
        exchange = self.channel.exchange

        async def disconnect(*args):
            await exchange(*args)
            if self.forwards:
                raise ConnectionError()

        async def replace():
            await asyncio.wait_for(asyncio.gather(self.task, return_exceptions=True), 3)
            self.channel.exchange = exchange
            self.task = await self.attach()

        self.channel.exchange = disconnect
        await self.interrupt(replace)
