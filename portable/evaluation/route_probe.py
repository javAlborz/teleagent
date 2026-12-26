"""Runs beside the provider key. Sends fixed recordings through the real routing request.

The caller prepends JOB, WORKERS and a meter that refuses requests beyond its allowance.
"""
import asyncio, base64, copy, json, time
from pathlib import Path
import websockets

job = json.loads(JOB)
URL = 'wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1'
WORST = 0.05
queue = list(reversed(job['cases']))


async def worker():
    head = {'Authorization': 'Bearer ' + Path('/run/provider').read_text().strip()}
    while queue:
        async with websockets.connect(URL, extra_headers=head, open_timeout=10, close_timeout=1) as ws:
            async def until(*kinds):
                while True:
                    event = json.loads(await asyncio.wait_for(ws.recv(), 25))
                    if event['type'] == 'error':
                        raise RuntimeError('provider error ' + str(event['error'].get('code')))
                    if event['type'] in kinds:
                        return event
            await ws.send(json.dumps({'type': 'session.update', 'session': {
                'type': 'realtime', 'tools': [], 'reasoning': {'effort': 'low'},
                'output_modalities': ['audio'], 'audio': {'input': {
                    'format': {'type': 'audio/pcmu'}, 'turn_detection': None}}}}))
            await until('session.updated')
            for _ in range(40):
                if not queue:
                    return
                case = queue.pop()
                audio = b'\xff' * 2400 + base64.b64decode(case['audio']) + b'\xff' * 6400
                await ws.send(json.dumps({'type': 'input_audio_buffer.append',
                                          'audio': base64.b64encode(audio).decode()}))
                await ws.send(json.dumps({'type': 'input_audio_buffer.commit'}))
                item = (await until('input_audio_buffer.committed'))['item_id']
                words = None
                if case.get('second'):
                    # The live phone asks both at once. In turn is enough here.
                    request = copy.deepcopy(job['second'])
                    request['response']['input'][0]['id'] = item
                    held = meter.ask(WORST)
                    await ws.send(json.dumps(request))
                    response = (await until('response.done'))['response']
                    meter.settle(held, response.get('usage'), len(audio) / 8000)
                    words = [p.get('arguments') for p in response['output'] if p['type'] == 'function_call']
                request = copy.deepcopy(job['routes'][case['route']])
                request['response']['input'][-1]['id'] = item
                request['response']['metadata'] = {'turn': item}
                held = meter.ask(WORST)
                start = time.monotonic()
                await ws.send(json.dumps(request))
                response = (await until('response.done'))['response']
                usage = response.get('usage') or {}
                meter.settle(held, usage, len(audio) / 8000)
                if response['status'] != 'completed':
                    # Never keep spending or score a run whose provider is failing.
                    raise RuntimeError('response ' + response['status'] + ' ' + str(
                        ((response.get('status_details') or {}).get('error') or {}).get('code')))
                calls = [p for p in response['output'] if p['type'] != 'reasoning']
                print(json.dumps(dict(id=case['id'], voice=case['voice'], second=words, ms=round(1000 * (time.monotonic() - start)),
                    status=response['status'], tokens=[usage.get('input_tokens'), usage.get('output_tokens')],
                    detail=usage.get('input_token_details'),
                    calls=[[c.get('name'), c.get('arguments')] for c in calls])), flush=True)


async def main():
    try:
        async with asyncio.TaskGroup() as group:
            for _ in range(min(WORKERS, 2)):
                group.create_task(worker())
    finally:
        meter.report()

asyncio.run(asyncio.wait_for(main(), 170))
