"""Runs beside the provider key. Speaks drafts, then transcribes the audio with a different model.

The caller prepends JOB, WORKERS and a meter that refuses requests beyond its allowance.
"""
import asyncio, base64, json, time
from pathlib import Path
import websockets

job = json.loads(JOB)
URL = 'wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1'
HEAD = {'Authorization': 'Bearer ' + Path('/run/provider').read_text().strip()}
PCMU = {'type': 'audio/pcmu'}


async def until(ws, *kinds):
    while True:
        event = json.loads(await asyncio.wait_for(ws.recv(), 40))
        if event['type'] == 'error':
            raise RuntimeError('provider error ' + str(event['error'].get('code')))
        if event['type'] in kinds:
            return event


async def worker(queue):
    async with websockets.connect(URL, extra_headers=HEAD, open_timeout=10, close_timeout=1, max_size=2**23) as ws:
        await ws.send(json.dumps({'type': 'session.update', 'session': {
            'type': 'realtime', 'tools': [], 'reasoning': {'effort': 'low'}, 'output_modalities': ['audio'],
            'audio': {'input': {'format': PCMU, 'turn_detection': None,
                                'transcription': {'model': 'gpt-transcribe', 'language': 'en'}},
                      'output': {'format': PCMU, 'voice': 'marin'}}}}))
        await until(ws, 'session.updated')
        while queue:
            n, request, text = queue.pop()
            # Covers the spoken line and its transcription.
            held = meter.ask(0.10)
            start = time.monotonic()
            await ws.send(json.dumps(request))
            audio, first, said = bytearray(), None, ''
            while True:
                event = await until(ws, 'response.output_audio.delta', 'response.output_audio_transcript.done', 'response.done')
                if event['type'].endswith('delta'):
                    first = first or round(1000 * (time.monotonic() - start))
                    audio.extend(base64.b64decode(event['delta']))
                elif event['type'].endswith('transcript.done'):
                    said += event['transcript']
                else:
                    meter.settle(held, event['response'].get('usage'))
                    meter.settle(meter.ask(0.01), None)
                    break
            await ws.send(json.dumps({'type': 'input_audio_buffer.append',
                                      'audio': base64.b64encode(bytes(audio) + b'\xff' * 4000).decode()}))
            await ws.send(json.dumps({'type': 'input_audio_buffer.commit'}))
            event = await until(ws, 'conversation.item.input_audio_transcription.completed',
                                'conversation.item.input_audio_transcription.failed')
            print(json.dumps(dict(n=n, text=text, said=said, independent=event.get('transcript'), first=first,
                                  seconds=round(len(audio) / 8000, 1))), flush=True)


async def main():
    queue = list(reversed(job))
    await asyncio.gather(*(worker(queue) for _ in range(min(WORKERS, 2))))

try:
    asyncio.run(asyncio.wait_for(main(), 170))
finally:
    meter.report()
