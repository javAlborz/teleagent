"""PBX-side call gate. A voice connection cannot create a call or pick its leg."""
import asyncio
import json
import math
import os
from pathlib import Path
import secrets
import struct
import uuid
import time

from dialogue import MODES
from inventory import check
from frames import ASK, ANSWER, START, NO_CREDIT, SOUND, MS, frame, send
from phone import Call, Ledger, Memory
from relay import Channel


async def special_information_tone(handset, call):
    """Three 340 ms tones, in 20 ms frames."""
    for hz in (950, 1400, 1800):
        # Each frame contains a whole number of cycles.
        pcm = struct.pack('<480h', *(round(6000 * math.sin(math.tau * hz * i / 24000)) for i in range(480)))
        for _ in range(17):
            if not call.live():
                return
            await send(handset, SOUND, pcm)
            await asyncio.sleep(.020)


class Line:
    """How well the caller's sound arrives. The handset sends 20 ms at a time without a pause, so a gap is the network's."""
    def __init__(self):
        self.first = self.last = None
        self.sound = self.gap = 0

    def heard(self, pcm):
        now = time.monotonic()
        self.first = now if self.first is None else self.first
        self.gap = max(self.gap, now - (self.last or now))
        self.last, self.sound = now, self.sound + len(pcm) / MS / 1000

    def report(self):
        """Numbers only: seconds of sound that never came, and the longest gap in milliseconds."""
        lost = max(0, self.last - self.first - self.sound) if self.sound else 0
        return dict(lost=round(lost, 1), gap=round(1000 * self.gap))


class Journal:
    """What the phone heard, chose and answered, so a bad call can be explained afterwards.

    It stays in the state volume for seven days. No audio, and only the length of an agent's reply that was
    read out. Answers in the phone's own words are kept, and those can retell what an agent wrote.
    A journal problem never affects a call.
    """
    def __init__(self, folder):
        self.folder = folder

    def prune(self):
        oldest = time.strftime('%Y-%m-%d', time.gmtime(time.time() - 7 * 86400))
        for path in self.folder.glob('????-??-??.jsonl'):
            if path.stem <= oldest:
                path.unlink(missing_ok=True)
        # The end of the last call follows the same rule.
        Memory(self.folder.parent).trim()

    def write(self, call, **entry):
        try:
            self.folder.mkdir(mode=0o700, exist_ok=True)
            now = time.gmtime()
            row = dict(at=time.strftime('%Y-%m-%dT%H:%M:%SZ', now), call=call.identity[:8], **entry)
            path = self.folder / time.strftime('%Y-%m-%d.jsonl', now)
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), 'a') as f:
                f.write(json.dumps(row) + '\n')
        except (OSError, TypeError, ValueError):
            print('Call journal unavailable', flush=True)

    async def keep(self):
        while True:
            try:
                self.prune()
            except OSError:
                print('Call journal unavailable', flush=True)
            await asyncio.sleep(3600)


class Gate:
    def __init__(self, state, mode):
        self.mode = mode
        self.journal = Journal(Path(state) / 'calls')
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
        if self.mode == 'realtime':
            # Even a complete local lock does not prove that native agents stopped.
            # A request in progress can hold the link or drop it. Keep trying until the broker answers.
            result, until = {}, time.monotonic() + 25
            while not result and time.monotonic() < until:
                if self.channel.writer and not self.channel.busy:
                    try:
                        result = await self.channel.request({
                            'action': 'panic', 'operation': 'job_' + secrets.token_hex(32)
                        }, lambda: not self.ledger.unlocked())
                        continue
                    except Exception:
                        pass
                await asyncio.sleep(.1)
            if result.get('state') == 'locked' and result.get('deliveryQuiesced') is True:
                print('Phone and broker locked. Native agents may still be running.', flush=True)
                return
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
            call.sound = Line()
            started = time.monotonic()
            self.active = call
            self.journal.write(call, event='start', leg=leg)
            try:
                async with asyncio.timeout(1800):
                    await self.conversation(reader, writer, call, leg)
            finally:
                call.closed = True
                self.active = None
                call.memory.save(call)
                self.journal.write(call, event='end', seconds=int(time.monotonic() - started), **call.sound.report())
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
        follower = set()
        ending = False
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
                                          'selected': call.target is not None,
                                          **({'speech': call.preferences.speech._asdict()} if mode == 'natural' else {})})

            async def incoming():
                while call.live():
                    kind, data = await frame(pbx)
                    if kind == 0:
                        return
                    if kind == 3 and data == b'9':
                        await self.panic()
                        return
                    check(kind in (3, SOUND))
                    if kind == SOUND:
                        call.sound.heard(data)
                    if not ending:
                        await send(voice, kind, data)

            async def answer(query):
                began, reply = time.monotonic(), None
                try:
                    check(paired and peer is self.channel.writer)
                    if mode != 'commands':
                        check(type(query['tool']) is dict)
                    if mode in ('commands', 'hybrid'):
                        check(type(query['text']) is str)
                    async with call.line:
                        reply = await call.respond(query['item'], query.get('text'), tool=query.get('tool'),
                                                   direct=mode == 'direct', words=query.get('quote'),
                                                   turn=query.get('turn'), natural=mode == 'natural',
                                                   read=query.get('read'), own=query.get('own'))
                    said = (f'(agent reply, {len(reply)} characters)' if call.quoting else
                            '(answered from this call)' if call.question else reply)
                    delivery, call.delivery = call.delivery, None
                    sent = 'unknown' if delivery == 'outcome_unknown' else delivery is not None
                    self.journal.write(call, event='request', heard=query.get('tool') or query.get('text'),
                                       second=query.get('quote'), read=query.get('read') is not None,
                                       line=query.get('line'), before=query.get('own') or None, answered=said, sent=sent,
                                       waiting=call.draft is not None, ms=int(1000 * (time.monotonic() - began)),
                                       **({'refusals': call.refusals} if call.refusals else {}))
                    if call.closed:
                        voice.close()
                        return
                    if call.live() and peer is self.channel.writer:
                        result = {'item': query['item'], 'selected': call.target is not None,
                                  'reply': reply[:5000]}
                        if delivery is not None:
                            result['receipt'] = True
                        if mode == 'natural':
                            draft = call.draft
                            result['speech'] = call.preferences.speech._asdict()
                            result['outcome'] = call.outcome
                            result['scene'] = call.scene()
                            # The voice answers in its own words. There is no line to read out.
                            result['question'] = call.question
                            result['said'] = call.quoting
                            if call.dropped and not call.question:
                                result['reply'] = 'I dropped the waiting draft. ' + result['reply']
                            result['draft'] = draft and dict(key=draft.key, session=draft.session, name=draft.about(),
                                                             message=draft.message, aloud=draft.aloud())
                        await send(voice, ANSWER, result)
                except Exception as error:
                    self.journal.write(call, event='failed', error=type(error).__name__, answered=reply is not None)
                    if call.live():
                        voice.close()

            async def look():
                try:
                    async with call.line:
                        await call.open()
                    await send(voice, ANSWER, {'scene': call.scene()})
                    if found := await call.since():
                        news, said = found
                        self.journal.write(call, event='news', answered=said)
                        call.record(('phone', said))
                        await send(voice, ANSWER, {'news': news, 'session': 0, 'said': said, 'scene': call.scene(),
                                                   'unsent': call.past and call.past['unsent'] and call.past['unsent']['note']})
                except Exception:
                    # Each request still looks for itself.
                    return

            async def follow():
                """Read out new messages from the sessions the caller is waiting for."""
                while call.live():
                    await asyncio.sleep(.25)
                    for watch in list(call.watches.values()):
                        if not call.preferences.speech.updates or call.draft or pending or time.monotonic() < watch['due']:
                            continue
                        try:
                            async with call.line:
                                if not call.preferences.speech.updates:
                                    break
                                news = await call.poll(watch)
                                said = call.quoting
                        except Exception:
                            continue
                        if news:
                            self.journal.write(call, event='news', answered=f'(agent reply, {len(news)} characters)')
                            call.record(('phone', said))
                            await send(voice, ANSWER, {'news': news, 'session': watch['slot'], 'said': said, 'scene': call.scene()})

            async def outgoing():
                nonlocal ending
                while call.live():
                    kind, data = await frame(source)
                    if kind == 0:
                        return
                    if kind == NO_CREDIT:
                        check(self.mode == 'realtime' and data in (b'', b'receipt'))
                        # Stop dispatch before yielding. Keep reading the handset for hangup and panic.
                        ending = True
                        for work in pending | follower:
                            work.cancel()
                        if call.delivery is not None or data == b'receipt':
                            self.journal.write(call, event='insufficient_quota', outcome='outcome_unknown')
                        else:
                            self.journal.write(call, event='insufficient_quota')
                            await special_information_tone(handset, call)
                        return
                    if kind == ASK:
                        check(paired and not pending)
                        query = json.loads(data)
                        fields = {'item'}
                        if mode == 'direct':
                            fields.update(('quote', 'turn'))
                        if mode == 'natural':
                            fields.update(('quote', 'read', 'turn', 'line', 'own'))
                        if mode in ('commands', 'hybrid'):
                            fields.add('text')
                        if mode != 'commands':
                            fields.add('tool')
                        check(set(query) == fields)
                        work = asyncio.create_task(answer(query))
                        pending.add(work)
                        work.add_done_callback(pending.discard)
                    else:
                        check(kind == SOUND and 0 < len(data) <= 120 * MS and not len(data) % 2)
                        await send(handset, kind, data)

            tasks = {asyncio.create_task(incoming()), asyncio.create_task(outgoing())}
            if paired and mode == 'natural':
                follower.update((asyncio.create_task(look()), asyncio.create_task(follow())))
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            call.closed = True
            for task in tasks | pending | follower:
                task.cancel()
            await asyncio.gather(*(tasks | pending | follower), return_exceptions=True)
            voice.close()
