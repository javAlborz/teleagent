"""PBX-side call gate. A voice connection cannot create a call or pick its leg."""
import asyncio
import json
import os
import secrets
import uuid
import time

from dialogue import MODES
from inventory import check
from frames import ASK, ANSWER, START, frame, send
from phone import Call, Ledger
from relay import Channel

class Gate:
    def __init__(self, state, mode):
        self.mode = mode
        self.doors = {uuid.UUID(value).bytes: key for key, value in
                      json.loads((state / 'doors').read_bytes()).items()}
        check(set(self.doors.values()) == {'7', '77', '9'})
        self.ledger = Ledger(state / 'phone.db')
        self.channel = Channel(state / 'relay')
        self.active = None

    async def panic(self):
        self.ledger.stop()
        if self.active:
            self.active.closed = True
        if self.mode == 'realtime' and self.channel.writer:
            # Even a complete local lock does not prove that native agents stopped.
            try:
                result = await self.channel.request({
                    'action': 'panic', 'operation': 'job_' + secrets.token_hex(32)
                }, lambda: not self.ledger.unlocked())
                if result.get('state') == 'locked' and result.get('deliveryQuiesced') is True:
                    print('Phone and broker locked. Native agents may still be running.', flush=True)
                    return
            except Exception:
                pass
        print('PARTIAL: phone locked, remote delivery not confirmed quiescent', flush=True)

    async def client(self, reader, writer):
        try:
            kind, secret = await asyncio.wait_for(frame(reader), 3)
            check(kind == 1 and len(secret) == 16)
            leg = self.doors[secret]
            if leg == '9':
                await self.panic()
                return
            check(not self.active and self.ledger.unlocked())
            call = Call(self.ledger, self.channel, leg == '77',
                        lambda: not reader.at_eof() and not writer.is_closing())
            started = time.monotonic()
            self.active = call
            try:
                async with asyncio.timeout(600):
                    await self.conversation(reader, writer, call, leg)
            finally:
                call.closed = True
                self.active = None
                print(f'Call ended. Resume={leg == "77"} seconds={int(time.monotonic()-started)} '
                      f'requests={len(call.seen)} selected={call.target is not None}', flush=True)
        except Exception:
            pass
        finally:
            # Asterisk reads a bare close as silence and keeps the caller waiting. Type 0 hangs up.
            if not writer.is_closing():
                writer.write(bytes(3))
            writer.close()

    async def conversation(self, pbx, handset, call, leg):
        source, voice = await asyncio.wait_for(asyncio.open_connection('voice', 9092), 5)
        tasks = set()
        pending = set()
        paired = (self.mode == 'realtime' and self.channel.writer is not None
                  and (self.channel.state / 'bound').exists())
        peer = self.channel.writer
        try:
            # The PBX's route capability never leaves the gate.
            await send(voice, 1, bytes.fromhex(call.identity[:32]))
            if self.mode == 'realtime':
                mode = os.environ.get('PHONE_DIALOGUE', 'commands')
                check(mode in MODES)
                await send(voice, START, {'paired': paired, 'mode': mode, 'resume': leg == '77',
                                          'selected': call.target is not None})

            async def incoming():
                while call.live():
                    kind, data = await frame(pbx)
                    if kind == 0:
                        return
                    if kind == 3 and data == b'9':
                        await self.panic()
                        return
                    check(kind in (3, 0x10))
                    await send(voice, kind, data)

            async def answer(query):
                try:
                    check(paired and peer is self.channel.writer)
                    if mode != 'commands':
                        check(type(query['tool']) is dict)
                    if mode in ('commands', 'hybrid'):
                        check(type(query['text']) is str)
                    reply = await call.respond(query['item'], query.get('text'), tool=query.get('tool'),
                                               direct=mode == 'direct', words=query.get('quote'),
                                               turn=query.get('turn'), natural=mode == 'natural',
                                               read=query.get('read'))
                    if call.closed:
                        voice.close()
                        return
                    if call.live() and peer is self.channel.writer:
                        result = {'item': query['item'], 'selected': call.target is not None,
                                  'reply': reply[:5000]}
                        if mode == 'natural':
                            draft = call.draft
                            result['outcome'] = call.outcome
                            if call.dropped:
                                result['reply'] = 'I dropped the waiting draft. ' + result['reply']
                            result['draft'] = draft and dict(key=draft.key, session=draft.session,
                                                             message=draft.message, aloud=draft.aloud())
                        await send(voice, ANSWER, result)
                except Exception:
                    if call.live():
                        voice.close()

            async def outgoing():
                while call.live():
                    kind, data = await frame(source)
                    if kind == 0:
                        return
                    if kind == ASK:
                        check(paired and not pending)
                        query = json.loads(data)
                        fields = {'item'}
                        if mode == 'direct':
                            fields.update(('quote', 'turn'))
                        if mode == 'natural':
                            fields.update(('quote', 'read', 'turn'))
                        if mode in ('commands', 'hybrid'):
                            fields.add('text')
                        if mode != 'commands':
                            fields.add('tool')
                        check(set(query) == fields)
                        work = asyncio.create_task(answer(query))
                        pending.add(work)
                        work.add_done_callback(pending.discard)
                    else:
                        check(kind == 0x10 and 0 < len(data) <= 1920 and not len(data) % 2)
                        await send(handset, kind, data)

            tasks = {asyncio.create_task(incoming()), asyncio.create_task(outgoing())}
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            call.closed = True
            for task in tasks | pending:
                task.cancel()
            await asyncio.gather(*(tasks | pending), return_exceptions=True)
            voice.close()
