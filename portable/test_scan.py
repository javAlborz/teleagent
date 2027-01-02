"""Simulated publisher outages. No network, images or credentials."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

import scan

NOW = datetime(2027, 1, 2, 14, tzinfo=timezone.utc)
IMAGE = 'sha256:' + 'b'*64


def date(hours):
    return (NOW + hours*scan.HOUR).isoformat()


def metadata(hours=-55):
    return dict(Version=2, UpdatedAt=date(hours), NextUpdate=date(hours+24), DownloadedAt=date(-1))


def populate(folder, meta):
    folder.mkdir(parents=True)
    (folder/'metadata.json').write_text(json.dumps(meta))
    (folder/'trivy.db').write_bytes(b'test')
    return 'ta-db-v1-' + scan.digest(folder/'trivy.db') + '-' + scan.digest(folder/'metadata.json')


def evidence():
    return dict(descriptor=dict(name='grype', version='0.124.0', timestamp=date(-.1),
                                db=dict(status=dict(built=date(-9), valid=True, schemaVersion='v6.1.11'),
                                        providers=dict(ubuntu=dict(captured=date(-12), input='fixture')))),
                matches=[], distro=dict(name='ubuntu', version='24.04'),
                source=dict(type='image', target=dict(imageID=IMAGE)))


class Scanner(unittest.TestCase):
    def test_deadlines_have_headroom(self):
        for hours, secondary in ((-1, False), (-23, True), (-55, True), (-70.99, True)):
            self.assertEqual(scan.age(metadata(hours), NOW)[1], secondary)
        for meta in (metadata(1), metadata(-71), metadata(-72), dict(metadata(), NextUpdate=date(-48)),
                     dict(metadata(), Version=1), dict(metadata(), UpdatedAt='2027-01-02')):
            with self.assertRaises(ValueError):
                scan.age(meta, NOW)

    def test_network_loss_and_rollback(self):
        for online, stale in ((True, False), (False, True), (False, False)):
            with tempfile.TemporaryDirectory() as work:
                root = Path(work)/'audit'
                folder = root.parent/'teleagent-vulndb/db'
                key = populate(folder, metadata(-55 if stale else -6))
                if online:
                    populate(root/'download/db', metadata(-60))
                self.assertEqual(scan.select(root, key, online, NOW), stale)
                self.assertEqual((root/'cache/db/metadata.json').read_bytes(), (folder/'metadata.json').read_bytes())

    def test_missing_corrupt_or_expired_mirror(self):
        for case in ('missing', 'metadata.json', 'trivy.db', 'expired'):
            with tempfile.TemporaryDirectory() as work:
                root = Path(work)/'audit'
                folder = root.parent/'teleagent-vulndb/db'
                key = populate(folder, metadata(-90 if case == 'expired' else -5))
                if case in ('trivy.db', 'metadata.json'):
                    with (folder/case).open('ab') as out:
                        out.write(b' ')
                with self.assertRaises(ValueError):
                    scan.select(root, '' if case == 'missing' else key, False, NOW)

    def test_backup_check(self):
        self.assertEqual(scan.grype(evidence(), IMAGE, NOW), (date(-9), 'fixture'))
        for field, value in (('built', date(-24)), ('valid', False), ('built', date(1)), ('schemaVersion', 'v5')):
            report = evidence()
            report['descriptor']['db']['status'][field] = value
            with self.assertRaises(ValueError):
                scan.grype(report, IMAGE, NOW)
        for key in ('ignoredMatches', 'matches'):
            for severity in ('High', 'Critical', 'invalid'):
                report = evidence()
                report[key] = [dict(vulnerability=dict(severity=severity))]
                with self.assertRaises(ValueError):
                    scan.grype(report, IMAGE, NOW)
        with self.assertRaises(ValueError):
            scan.grype(evidence(), 'different', NOW)
