"""Complete synthetic calls against the real provider, one after another. Fake sessions, temporary ledgers.

Runs beside the provider key with SOURCES (module name to text), JOB, FIXTURE and a meter
prepended. The real voice process, controller gate, call state and owner adapter are used.
Nothing connects to the live controller, relay, broker or an agent.
"""
import asyncio, audioop, base64, collections, copy, json, os, sys, tempfile, time, types, uuid
from pathlib import Path
from websockets.legacy.client import WebSocketClientProtocol

jobs = json.loads(JOB)
jobs = jobs if type(jobs) is list else [jobs]
job = jobs[0]
os.environ.update(MODE='realtime', PHONE_DIALOGUE=job.get('mode', 'natural'))
for name, text in json.loads(SOURCES).items():
    module = types.ModuleType(name)
    module.__file__ = f'/reviewed/{name}.py'
    sys.modules[name] = module
    exec(compile(text, module.__file__, 'exec'), module.__dict__)
import media, voice
from frames import MS, SOUND, frame, send
from inventory import check
from owner import Owner, validate_request
exec(FIXTURE)
voice.SESSION['audio']['input'].update(job.get('input') or {})

WORST = job.get('worst', 0.10)
held, log, began = collections.deque(), [], time.monotonic()
real_recv, real_send = WebSocketClientProtocol.recv, WebSocketClientProtocol.send


def note(kind, **data):
    log.append(dict(at=round(time.monotonic() - began, 2), kind=kind, **data))


async def metered_send(self, message):
    if json.loads(message)['type'] == 'response.create':
        held.append(meter.ask(WORST))
    await real_send(self, message)


async def metered_recv(self):
    raw = await real_recv(self)
    event = json.loads(raw)
    if event['type'] == 'response.done' and held:
        response = event['response']
        meter.settle(held.popleft(), response.get('usage'), 5)
        for part in response['output']:
            if part['type'] == 'function_call':
                note('choice', name=part['name'], arguments=part['arguments'])
        if response['status'] == 'failed':
            note('provider failed')
    elif event['type'] == 'response.output_audio_transcript.done':
        note('spoken', text=event['transcript'], characters=len(event['transcript']))
    elif event['type'] == 'input_audio_buffer.speech_started':
        note('speech started')
    elif event['type'] == 'error':
        note('provider error', code=str(event['error'].get('code')),
             message=str(event['error'].get('message'))[:200])
    return raw

WebSocketClientProtocol.recv, WebSocketClientProtocol.send = metered_recv, metered_send


class Relay:
    """The relay contract without a network. The owner adapter still authorizes and validates."""
    def __init__(self, state, owner):
        self.state, self.owner, self.writer = state, owner, object()

    async def request(self, data, live):
        validate_request(data)
        check(live())

        async def authorize():
            check(live())
        try:
            return await self.owner.execute(data, authorize)
        except Exception:
            return {'state': 'outcome_unknown' if data['action'] == 'send' else 'unavailable'}


class Handset:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.queue, self.last, self.heard, self.closed = bytearray(), None, 0, False
        # A speakerphone feeds the phone's own voice back, late and quieter.
        self.echo = collections.deque([bytes(20 * MS)] * int(job.get('echo_ms', 200) / 20))
        self.fresh = collections.deque()

    async def listen(self):
        try:
            while True:
                kind, data = await frame(self.reader)
                if kind == SOUND and job.get('echo'):
                    self.fresh.append(audioop.mul(data, 2, job['echo']))
                # The phone also sends its silence.
                if kind == SOUND and any(data):
                    if self.last is None or time.monotonic() - self.last > 0.6:
                        note('phone starts talking')
                    self.last, self.heard = time.monotonic(), self.heard + 1
        except (asyncio.IncompleteReadError, ConnectionError):
            self.closed = True
            note('call closed')

    async def microphone(self):
        due = time.monotonic()
        while True:
            block, self.queue = bytes(self.queue[:20 * MS]), self.queue[20 * MS:]
            block = block.ljust(20 * MS, b'\0')
            if job.get('echo'):
                self.echo.append(self.fresh.popleft() if self.fresh else bytes(20 * MS))
                block = audioop.add(block, self.echo.popleft(), 2)
            await send(self.writer, SOUND, block)
            due += .020
            await asyncio.sleep(max(0, due - time.monotonic()))

    async def step(self, action):
        before = self.heard
        if 'after' in action:
            # Talk over the phone this many seconds after it starts its next sentence.
            async with asyncio.timeout(15):
                while self.heard == before and not self.closed:
                    await asyncio.sleep(.01)
            await asyncio.sleep(action['after'])
        elif 'pause' in action:
            await asyncio.sleep(action['pause'])
        else:
            async with asyncio.timeout(45):
                while not self.closed and (self.last is None or self.heard == before
                                           or time.monotonic() - self.last < job.get('wait', 1.1)):
                    await asyncio.sleep(.02)
        if 'replies' in action:
            # After the receipt, and after the first look at the old message.
            await asyncio.sleep(1)
            action['fixture'].replies.update(action['replies'])
        if 'clip' in action and not self.closed:
            note('caller', says=action['says'])
            clip = audioop.ulaw2lin(base64.b64decode(action['clip']), 2)
            self.queue.extend(audioop.ratecv(clip, 2, 1, 8000, 24000, None)[0])
            while self.queue and not self.closed:
                await asyncio.sleep(.01)
            note('caller done')


async def main():
    with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
        root = Path(tmp)
        doors = {k: str(uuid.uuid4()) for k in ('7', '77', '9')}
        (root / 'doors').write_text(json.dumps(doors))
        (root / 'relay').mkdir()
        (root / 'relay' / 'bound').write_text('synthetic')
        fixture = Synthetic()
        for key, value in job['fixture'].items():
            setattr(fixture, key, copy.deepcopy(value))
        gate = media.Gate(root, 'realtime')

        async def starter(request):
            reply = await fixture.starter(request)
            if 'id' in reply:
                def join(name=request['name']):
                    # The host lists it a little later, after the others.
                    fixture.labels.append(name)
                    fixture.kinds[name], fixture.grouped[name] = request['agent'], request['group']
                    fixture.replies[name] = 'I started on it. The first result is there.'
                asyncio.get_running_loop().call_later(12, join)
            return reply

        def sofar():
            note('sent so far', messages=list(fixture.sent), to=list(fixture.targets), started=[
                [r[k] for k in ('agent', 'group', 'name', 'message')] for r in fixture.starts if r['action'] == 'start'])
        gate.channel = Relay(root / 'relay', Owner('1' * 64, fixture.rpc, starter))
        original = asyncio.open_connection
        async with await asyncio.start_server(voice.call, '127.0.0.1', 0) as audio, \
                await asyncio.start_server(gate.client, '127.0.0.1', 0) as pbx:
            async def redirect(host, port, **kwargs):
                check(host == 'voice' and port == 9092)
                return await original('127.0.0.1', audio.sockets[0].getsockname()[1], **kwargs)
            asyncio.open_connection = redirect
            for leg, script in job['calls']:
                if leg == 'meanwhile':
                    # What the agents wrote between two calls.
                    fixture.replies.update(script)
                    continue
                note('dial', leg=leg)
                reader, writer = await original('127.0.0.1', pbx.sockets[0].getsockname()[1])
                await send(writer, 1, uuid.UUID(doors[leg]).bytes)
                phone = Handset(reader, writer)
                tasks = [asyncio.create_task(phone.listen()), asyncio.create_task(phone.microphone())]
                try:
                    for action in script:
                        await phone.step(dict(action, fixture=fixture))
                        sofar()
                    if script:
                        await phone.step({})
                except TimeoutError:
                    note('silence')
                finally:
                    sofar()
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    writer.close()
                    while voice.busy or gate.active:
                        await asyncio.sleep(.02)
        note('ledger', states=[r[0] for r in gate.ledger.db.execute('SELECT state FROM delivery ORDER BY rowid')])
        gate.ledger.db.close()

try:
    for job in jobs:
        note('play', name=job.get('name'))
        original = asyncio.open_connection
        try:
            asyncio.run(asyncio.wait_for(main(), job.get('limit', 150)))
        except Exception as exc:
            note('stopped', error=type(exc).__name__)
        asyncio.open_connection, voice.busy = original, False
        while log:
            print(json.dumps(log.pop(0)), flush=True)
finally:
    meter.spent += sum(held)
    meter.held = 0
    meter.report()
