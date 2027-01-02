import asyncio
import base64
import http.client
import json
from pathlib import Path
import runpy
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

import bridge
import controller
import device
import discover
from frames import MS
from inventory import encode, report, save, snapshot, validate
from smoke import ROW
from voice import Output, frame, receive_audio

CLI = runpy.run_path(str(Path(__file__).with_name('teleagent')))


class Pairing(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.current = self.root / 'current'
        CLI['certificate'](self.root)
        self.peer = bridge.endpoint(controller.invite('127.0.0.1', self.root))
        self.server = await controller.Server(self.root, self.current).start('127.0.0.1', 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.key = '11' * 32

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()

    async def test_real_tls_pair_publish_and_revoke(self):
        pair = {'pair': self.key}
        with self.assertRaises(ValueError):
            await bridge.exchange({**self.peer, 'pin': '00' * 32}, pair, self.port)
        await bridge.exchange(self.peer, pair, self.port)
        with self.assertRaises(asyncio.IncompleteReadError):
            await bridge.exchange(self.peer, pair, self.port)
        client = {**self.peer, 'key': self.key}
        for data in ({'command': 'anything'}, {'rows': [{**ROW, 'path': '/test'}]}):
            with self.assertRaises(asyncio.IncompleteReadError):
                await bridge.exchange(client, data, self.port)
        await bridge.exchange(client, {'rows': [ROW]}, self.port)
        self.assertEqual(snapshot(self.current), [ROW])
        self.assertEqual(report(snapshot(self.current)), 'codex native 1 waiting')
        controller.revoke(self.root, self.current)
        self.assertFalse(self.current.exists())
        with self.assertRaises(asyncio.IncompleteReadError):
            await bridge.exchange(client, {'rows': [ROW]}, self.port)

    def test_expired_invite_and_wrong_challenge(self):
        payload = {'pair': self.key}
        signed = controller.proof(self.peer['key'], b'a', payload)
        for offset, challenge in [(0, b'b'), (301, b'a')]:
            with patch('controller.time.time', return_value=time.time() + offset), self.assertRaises(ValueError):
                controller.accept(self.root, self.current, challenge,
                                  {'content': payload, 'proof': signed})
        self.assertFalse((self.root / 'bound').exists())

    def test_stale_data(self):
        for offset in (-36, 60):
            save(self.current, encode({'time': time.time() + offset, 'rows': [ROW]}))
            with self.assertRaises(ValueError):
                snapshot(self.current)

    def test_workspace_scope(self):
        allowed = self.root / 'ok'
        ignored = self.root / 'secret'
        allowed.mkdir()
        ignored.mkdir()
        linked = allowed / 'linked'
        linked.symlink_to(ignored)
        self.assertTrue(discover.eligible(str(allowed), [allowed], []))
        self.assertFalse(discover.eligible(str(linked), [allowed], []))
        self.assertFalse(discover.eligible(str(linked), [self.root], [ignored]))
        with patch.object(discover, 'HOME', self.root):
            self.assertTrue(discover.eligible(str(self.root), [self.root], []))
            self.assertFalse(discover.eligible(str(allowed), [self.root], []))

    def test_strict_data(self):
        for rows in ([ROW, ROW], [{**ROW, 'state': 'do work'}], [dict(ROW, unread=1)],
                     [{**ROW, 'id': 'private session name'}], [dict(ROW, provider='shell')]):
            with self.assertRaises(ValueError):
                validate(rows)
        for host in ('10-0-0-1', '8-8-8-8', '127-0-0-2'):
            with self.assertRaises(ValueError):
                bridge.endpoint(host + '.' + '00' * 32 + '.' + '11' * 32)

    def test_settings_follow_the_release(self):
        ids = ['%08x-1111-4222-8333-444444444444' % n for n in range(3)]
        old = '[handset]\n' + ''.join(f'exten => {leg},1,Answer()\n same => n,Set(TIMEOUT(absolute)=600)\n'
                                      f' same => n,AudioSocket({i},controller:9091)\n same => n,Hangup()\n' for leg, i in zip(('7', '77', '9'), ids))
        with tempfile.TemporaryDirectory() as tmp, patch.dict(CLI['tune'].__globals__, ROOT=Path(tmp)), patch('os.chown'):
            root = Path(tmp)
            (root / 'private').mkdir()
            for release in ('before', 'now'):
                (root / 'versions' / release).mkdir(parents=True)
            (root / 'versions/now/wide').touch()
            (root / 'versions/now/long-calls').touch()
            files = root / 'pjsip.conf', root / 'private/lines.conf'
            new = CLI['sip']('10.0.0.1', 'sample')
            narrow = new.replace('allow=opus\n', ''), old
            for path, text in zip(files, narrow):
                path.write_text(text)
            wide = new, old.replace('=600)', '=1800)')
            for i in ids:
                wide = new, wide[1].replace(f'AudioSocket({i},controller:9091)', f'Dial(AudioSocket/controller:9091/{i}/c(slin24),10)')
            # An upgrade, the same release again, a rollback, and the next upgrade.
            for release, want in (('now', wide), ('now', wide), ('before', narrow), ('before', narrow), ('now', wide)):
                CLI['tune'](release)
                self.assertEqual(tuple(path.read_text() for path in files), want, release)
            files[1].write_text(old.replace(ids[1], 'x'))
            with self.assertRaises(ValueError):
                CLI['tune']('now')

    def test_picker(self):
        lines = ('%1|33|codex|/test|1:33:1800000000:101\n'
                 '%2|42|claude|/test|1:42:1800000000:010\n'
                 '%3|49|claude|/test|1:42:1800000000:010\n')
        states = list(discover.panes(lines, 1800000001))
        self.assertEqual([x[-2:] for x in states],
                         [('waiting', True), ('working', False), ('unknown', False)])
        self.assertTrue(all(x[-2] == 'unknown' for x in discover.panes(lines, 1800000021)))

    async def test_interruption(self):
        events = [{'type': 'response.output_audio.delta', 'item_id': 'a',
                   'delta': base64.b64encode(b'a' * 160).decode()},
                  {'type': 'input_audio_buffer.speech_started'},
                  {'type': 'response.output_audio.delta', 'item_id': 'a', 'delta': 'YWJj'}]
        sent = []

        class Fake:
            async def __aiter__(self):
                for event in events:
                    yield json.dumps(event)

            async def send(self, value):
                sent.append(json.loads(value))

        out = Output()
        # Seven tenths of a second of this answer were heard.
        out.item, out.played = 'a', 700 * MS
        await out.events(Fake())
        self.assertFalse(out.audio)
        self.assertEqual(sent[0], dict(type='conversation.item.truncate', item_id='a', content_index=0, audio_end_ms=700))

    def test_the_handset_is_offered_opus_first(self):
        # The handset follows this order. G.711 is for a phone without Opus.
        settings = CLI['sip']('10.0.0.1', 'x')
        self.assertEqual([line for line in settings.splitlines() if 'allow=' in line], ['disallow=all', 'allow=opus', 'allow=ulaw'])

    async def test_audio(self):
        reader = asyncio.StreamReader()
        reader.feed_data(b'\x13\x00\x02hi\x03\x00\x019')
        reader.feed_eof()
        audio = []

        async def collect(pcm):
            audio.append(pcm)
        await receive_audio(reader, collect)
        self.assertEqual(audio, [b'hi'])
        reader.feed_eof()
        with self.assertRaises(asyncio.IncompleteReadError):
            await frame(reader)
        # Telephone sound from an older PBX ends the call. It never plays at the wrong speed.
        reader = asyncio.StreamReader()
        reader.feed_data(b'\x10\x00\x02hi')
        with self.assertRaises(ValueError):
            await receive_audio(reader, collect)

    def test_provisioning(self):
        xml = device.profile('100.80.0.2', 'sample-secret')
        self.assertIn(b'sip:1001@100.80.0.2', xml)
        self.assertEqual(ET.fromstring(xml).tag.split('}')[-1], 'config')
        handler = device.handler('/invite.xml', xml, time.monotonic() + 2)
        with device.http.server.HTTPServer(('127.0.0.1', 0), handler) as server:
            server.used = False
            for path, code in [('/bad.xml', 404), ('/invite.xml', 200), ('/invite.xml', 404)]:
                thread = threading.Thread(target=server.handle_request)
                thread.start()
                client = http.client.HTTPConnection(*server.server_address, timeout=1)
                client.request('GET', path)
                result = client.getresponse()
                self.assertEqual(result.status, code)
                body = result.read()
                self.assertEqual(b'sample-secret' in body, code == 200)
                client.close()
                thread.join(2)
