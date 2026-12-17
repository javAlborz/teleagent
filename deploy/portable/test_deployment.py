"""Contract tests with disposable paths and no kubeconfig or live state."""
from pathlib import Path
import json
import runpy
import tempfile
import unittest
from unittest.mock import patch

here = Path(__file__).parent
manifest = runpy.run_path(str(here/'manifests.py'))
setup = runpy.run_path(str(here/'setup.py'))
pins = json.loads((here/'oci.json').read_text())


class Profile(unittest.TestCase):
    def resources(self, mode='staged'):
        ns = 'teleagent-lab' if mode=='lab' else 'teleagent'
        docs = manifest['objects'](ns, mode, 'test', pins)
        return {(o['kind'], o['metadata']['name']): o['spec'] for o in docs}

    def test_isolation(self):
        for mode in ('lab','staged','private-test'):
            entries = self.resources(mode)
            self.assertEqual(len(entries),14)
            for role in pins:
                spec = entries['Deployment',role]
                self.assertEqual(spec['replicas'],0 if mode=='staged' else 1)
                self.assertEqual(spec['strategy'],dict(type='Recreate'))
                pod = spec['template']['spec']
                self.assertFalse(pod['automountServiceAccountToken'])
                self.assertTrue(pod['securityContext']['runAsNonRoot'])
                c, = pod['containers']
                self.assertEqual(c['image'].split('@sha256:')[1],pins[role])
                self.assertEqual(c['imagePullPolicy'],'Never')
                self.assertTrue(c['securityContext']['readOnlyRootFilesystem'])
                for v in pod['volumes']:
                    self.assertNotIn('hostPath',v)
                    if 'secret' in v:
                        self.assertEqual(v['secret']['secretName'],'teleagent-'+role)
                inventory = [v for v in c['volumeMounts'] if v['name']=='inventory']
                if role=='voice':
                    self.assertTrue(inventory[0]['readOnly'])
                self.assertEqual('state' in {v['name'] for v in pod['volumes']},role=='controller')
            self.assertEqual(entries['NetworkPolicy','isolate']['podSelector'],{})
            self.assertEqual(entries['NetworkPolicy','voice']['egress']==[],mode=='lab')
            for (kind,_), spec in entries.items():
                if kind=='Service':
                    self.assertEqual(spec['type'],'ClusterIP')

    def test_fail_closed(self):
        render=manifest['objects']
        for argv in [('default','lab','node',pins),('teleagent','lab','node',pins),
                     ('teleagent-lab','private-test','node',pins),('teleagent','staged',None,pins),
                     ('teleagent','staged','node',{**pins,'voice':'latest'}),
                     ('teleagent','staged','node',{**pins,'voice':pins['pbx']})]:
            with self.assertRaises(ValueError):
                render(*argv)

    def test_archive_rejected_before_docker(self):
        with tempfile.TemporaryDirectory() as work:
            path=Path(work)/'lab.tar'
            path.write_bytes(b'wrong input')
            with patch('subprocess.run') as cmd, self.assertRaises(SystemExit):
                setup['load_bundle'](path)
            cmd.assert_not_called()

    def test_exact_identity_for_both_docker_stores(self):
        configs=json.loads((here/'images.json').read_text())
        for role, manifest in pins.items():
            def verify(image):
                setup['check_image'](role, image, configs[role], manifest)
            classic=dict(Os='linux',Architecture='amd64',Id='sha256:'+configs[role])
            pointer=dict(mediaType='application/vnd.oci.image.manifest.v1+json',digest='sha256:'+manifest)
            modern=dict(classic,Id=pointer['digest'],Descriptor=pointer)
            verify(classic)
            verify(modern)
            other=next(k for k in pins if k!=role)
            for bad in (dict(classic,Id=pointer['digest']),dict(classic,Id='sha256:'+configs[other]),
                        dict(classic,Architecture='arm64'),dict(modern,Id=classic['Id']),
                        dict(modern,Descriptor={}),dict(modern,Descriptor='bogus'),
                        dict(modern,Descriptor=dict(pointer,mediaType='application/vnd.oci.image.index.v1+json')),
                        dict(modern,Descriptor=dict(pointer,digest='sha256:'+pins[other])),
                        dict(modern,Id=pointer['digest'][:19])):
                with self.assertRaises(SystemExit):
                    verify(bad)


if __name__ == '__main__':
    unittest.main()
