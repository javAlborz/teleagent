"""Whole conversations with the real model and the real call state. The caller types, nobody speaks.

Runs beside the provider key with SOURCES (module name to text), JOB, FIXTURE, WORKERS and a meter prepended.
Nothing connects to the live controller, relay, broker or an agent. Speech is tested by the other probes.
"""
import asyncio, json, sys, tempfile, time, types
from pathlib import Path
import websockets

job = json.loads(JOB)
for name, text in json.loads(SOURCES).items():
    module = types.ModuleType(name)
    module.__file__ = f'/reviewed/{name}.py'
    sys.modules[name] = module
    exec(compile(text, module.__file__, 'exec'), module.__dict__)
import dialogue
from inventory import check
from owner import Owner, validate_request
from phone import Call, Ledger, mark
exec(FIXTURE)
URL = 'wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1'
WORST = 0.06
queue = list(reversed(job['talks']))


class Channel:
    def __init__(self, owner):
        self.owner = owner

    async def request(self, data, live):
        validate_request(data)

        async def authorize():
            check(live())
        try:
            return await self.owner.execute(data, authorize)
        except Exception:
            return {'state': 'outcome_unknown' if data['action'] in ('send', 'start') else 'unavailable'}


async def ask(ws, response):
    held, start = meter.ask(WORST), time.monotonic()
    await ws.send(json.dumps({'type': 'response.create', 'response': response}))
    while True:
        event = json.loads(await asyncio.wait_for(ws.recv(), 25))
        if event['type'] == 'error':
            raise RuntimeError('provider error ' + str(event['error'].get('code')) + ' ' + str(event['error'].get('message'))[:200])
        if event['type'] == 'response.done':
            done = event['response']
            meter.settle(held, done.get('usage'))
            check(done['status'] == 'completed')
            return done, round(1000 * (time.monotonic() - start))


async def play(ws, case):
    fixture = Synthetic()
    fixture.labels, fixture.panes, fixture.replies = list(job['labels']), [tuple(p) for p in job['panes']], dict(case['replies'])
    fixture.kinds, fixture.grouped = dict(job['kinds']), dict(job['grouped'])
    fixture.spots = dict(groups=job['groups'], names=job['labels'])
    rows, talk, draft, read = [], [], None, None
    with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
        ledger = Ledger(Path(tmp) / 'phone.db')
        call = Call(ledger, Channel(Owner('1' * 64, fixture.rpc, fixture.starter)), False, lambda: True)
        await call.open()
        if past := case.get('past'):
            # What an earlier call left behind. The first call here only tells the reference of each session.
            at = time.time() - 60 * past['minutes']
            follow = [[next(r['target'] for r in call.rows if r and r['label'] == name),
                       mark(fixture.replies[name] if state == 'same' else state), True] for name, state in past['follow'].items()]
            unsent = past['unsent'] and dict(past['unsent'], note=f"Your last message for {past['unsent']['to']} was not sent.")
            call.memory.path.parent.mkdir()
            call.memory.path.write_text(json.dumps(dict(at=at, about=past['about'], unsent=unsent, follow=follow, talk=[[at, line] for line in past['talk']],
                                                        sent=[[at, sent] for sent in past['sent']])))
            call = Call(ledger, call.channel, False, lambda: True)
            await call.open()
            check(call.past)
            found = await call.since()
            if found:
                talk.append(('phone', found[1]))
            rows.append(dict(say='<opening>', reply=found[0] if found else ''))
        for n, step in enumerate(case['steps'], 1):
            if 'say' not in step:
                fixture.replies.update(step)
                continue
            if step['say'] == '<news>':
                before = len(rows)
                for watch in call.watches.values():
                    for _ in range(3):
                        if news := await call.poll(watch):
                            talk.append(('phone', call.quoting or news))
                            rows.append(dict(say='<news>', reply=news))
                check(len(rows) > before)
                continue
            request = dialogue.converse(['now'], call.scene(), talk, draft and dict(session=draft.session, name=draft.about(), message=draft.message))
            request['response']['input'][-1] = dialogue.message('user', step['say'])
            done, ms = await ask(ws, request['response'])
            tool, reply = None, 'I could not understand that. Please repeat.'
            try:
                tool = dialogue.completed(done, True)
            except (ValueError, KeyError, TypeError):
                rows.append(dict(say=step['say'], broken=json.dumps(done['output'])[:4000]))
            if tool:
                reply = await call.respond(f'i{n}', None, tool=tool, natural=True, turn=n, words=step['say'], read=read)
                talk.append(('caller', json.loads(tool['arguments'])['heard']))
                if call.question:
                    done, _ = await ask(ws, dict(dialogue.respond(call.scene(), talk), conversation='none', output_modalities=['text'], tool_choice='none'))
                    reply = ' '.join(c.get('text', '') for o in done['output'] if o['type'] == 'message' for c in o['content'])
                elif call.dropped:
                    reply = 'I dropped the waiting draft. ' + reply
            for new in call.started.values():
                # The host lists it a little later. Here it does so at once, after the others.
                fixture.labels.append(new['label'])
                fixture.kinds[new['label']], fixture.grouped[new['label']] = new['provider'], new['groups'][0]
            draft = call.draft
            if draft and reply == draft.aloud():
                read = draft.key
            talk.append(('phone', call.quoting or reply))
            rows.append(dict(say=step['say'], tool=tool and [tool['name'], json.loads(tool['arguments'])], reply=reply, ms=ms,
                             question=call.question, tokens=(done.get('usage') or {}).get('input_tokens')))
            if call.closed:
                break
            for watch in call.watches.values():
                # A real call looks at the old message right after sending, before an agent can answer.
                if watch['seen'] is None:
                    check(await call.poll(watch) is None)
        ledger.db.close()
    sent = [(fixture.labels[n - 1], text) for n, text in zip(fixture.targets, fixture.sent)]
    started = [[r[k] for k in ('agent', 'group', 'name', 'message')] for r in fixture.starts if r['action'] == 'start']
    print(json.dumps(dict(name=case['name'], rows=rows, sent=sent, started=started, closed=call.closed)), flush=True)


async def worker():
    head = {'Authorization': 'Bearer ' + Path('/run/provider').read_text().strip()}
    while queue:
        async with websockets.connect(URL, extra_headers=head, open_timeout=10, close_timeout=1, max_size=2**23) as ws:
            await ws.send(json.dumps({'type': 'session.update', 'session': {'type': 'realtime', 'tools': [], 'reasoning': {'effort': 'low'}}}))
            for _ in range(20):
                if not queue:
                    return
                await play(ws, queue.pop())


async def main():
    try:
        async with asyncio.TaskGroup() as group:
            for _ in range(min(WORKERS, 2)):
                group.create_task(worker())
    finally:
        meter.report()

asyncio.run(asyncio.wait_for(main(), 280))
