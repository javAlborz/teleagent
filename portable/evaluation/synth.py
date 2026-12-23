"""Runs beside the provider key. Speaks lines once, for reuse as fixed fixtures.

The caller prepends JOB and a meter that refuses requests beyond its allowance.
"""
import asyncio, base64, json, re, sys
from pathlib import Path
import websockets

job = json.loads(JOB)
URL = 'wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1'


def words(text):
    return re.findall(r'[a-z0-9]+', text.lower().replace("'", ''))


async def main():
    head = {'Authorization': 'Bearer ' + Path('/run/provider').read_text().strip()}
    for voice, lines in job.items():
        async with websockets.connect(URL, extra_headers=head, open_timeout=8, close_timeout=2, max_size=2**23) as ws:
            pcmu = {'type': 'audio/pcmu'}
            await ws.send(json.dumps({'type': 'session.update', 'session': {
                'type': 'realtime', 'tools': [], 'reasoning': {'effort': 'low'}, 'output_modalities': ['audio'],
                'audio': {'input': {'format': pcmu, 'turn_detection': None},
                          'output': {'format': pcmu, 'voice': voice}}}}))
            for key, line in lines:
                for attempt in range(3):
                    held = meter.ask(0.05)
                    await ws.send(json.dumps({'type': 'response.create', 'response': {
                        'conversation': 'none', 'input': [], 'tool_choice': 'none',
                        'instructions': 'You are a voice actor on a phone call. Say exactly this line in a natural, '
                                        'casual way and nothing else: ' + line}}))
                    audio, said = bytearray(), ''
                    while True:
                        event = json.loads(await asyncio.wait_for(ws.recv(), 15))
                        if event['type'] == 'error':
                            raise SystemExit('provider error ' + str(event['error'].get('code')))
                        if event['type'] == 'response.output_audio.delta':
                            audio.extend(base64.b64decode(event['delta']))
                        if event['type'] == 'response.output_audio_transcript.done':
                            said = event['transcript']
                        if event['type'] == 'response.done':
                            meter.settle(held, event['response'].get('usage'))
                            break
                    if words(said) == words(line) and 800 < len(audio) < 120000:
                        break
                print(json.dumps(dict(id=key, voice=voice, exact=words(said) == words(line), said=said,
                                      audio=base64.b64encode(bytes(audio)).decode())), flush=True)

try:
    asyncio.run(asyncio.wait_for(main(), 150))
finally:
    meter.report()
