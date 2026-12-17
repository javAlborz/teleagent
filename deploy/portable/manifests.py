#!/usr/bin/env python3
"""Render secret-free Kubernetes resources for a private single-writer phone."""
import argparse
import json
from pathlib import Path
import re

ROLES = {'pbx': 20101, 'controller': 20103, 'voice': 20102}
SELECTOR = 'app.kubernetes.io/name'
SIP = [('TCP', 5061)] + [('UDP', p) for p in range(18000, 18010)]
PORTS = {'pbx': SIP, 'controller': [('TCP', 9091)], 'voice': [('TCP', 9092)],
         'status': [('TCP', 9443)], 'relay': [('TCP', 9445)]}
PREPARE = """import os, pathlib, tempfile
p = pathlib.Path('/state')
os.umask(0o077)
(p/'relay').mkdir(mode=0o700, exist_ok=True)
for key in ('doors','server.crt','server.key'):
    with tempfile.NamedTemporaryFile(dir=p, delete=False) as f:
        f.write((pathlib.Path('/identity')/key).read_bytes())
    os.replace(f.name, p/key)
"""


def labels(role):
    return {SELECTOR: 'teleagent-' + role}


def peer(role):
    return {'podSelector': {'matchLabels': labels(role)}}


def net_ports(ports):
    return [dict(protocol=protocol, port=port) for protocol, port in ports]


def volumes(role):
    sources, mounts = [], []

    def mount(name, path, source, read=False, key=None):
        if not any(v['name'] == name for v in sources):
            sources.append(dict(name=name, **source))
        mounts.append(dict(name=name, mountPath=path, readOnly=read,
                           **({'subPath': key} if key else {})))

    def secret(name):
        return dict(secret=dict(secretName='teleagent-' + name, defaultMode=0o440))

    def claim(name):
        return dict(persistentVolumeClaim=dict(claimName='teleagent-' + name))

    mount('tmp', '/tmp', dict(emptyDir=dict(medium='Memory', sizeLimit='16Mi')))
    if role == 'pbx':
        mount('pbx', '/etc/asterisk/private', secret(role), True)
        mount('pbx', '/etc/asterisk/pjsip.conf', secret(role), True, 'pjsip.conf')
    else:
        mount('inventory', '/inventory', claim('inventory'), role == 'voice')
        if role == 'voice':
            mount('provider', '/run/provider', secret('voice'), True, 'provider')
        else:
            mount('state', '/state', claim('state'))
            sources.append(dict(name='identity', **secret('controller')))
    return sources, mounts


def deployment(role, uid, image, mode, node):
    sources, mounts = volumes(role)
    common = dict(image=image, imagePullPolicy='Never',
                  securityContext=dict(allowPrivilegeEscalation=False, readOnlyRootFilesystem=True,
                                       capabilities={'drop': ['ALL']}),
                  resources={'requests': {'cpu': '50m', 'memory': '64Mi'},
                             'limits': {'cpu': '1', 'memory': '384Mi'}})
    probe = ({'exec': {'command': ['/usr/sbin/asterisk', '-rx', 'core show uptime']}} if role == 'pbx'
             else {'tcpSocket': {'port': 9443 if role == 'controller' else 9092}})
    container = dict(name=role, **common, volumeMounts=mounts,
                     readinessProbe=dict(**probe, periodSeconds=5, timeoutSeconds=3,
                                         failureThreshold=3))
    if role != 'pbx':
        container['env'] = [dict(name='MODE', value='echo' if mode == 'lab' else 'realtime')]
    spec = dict(automountServiceAccountToken=False, enableServiceLinks=False,
                securityContext=dict(runAsNonRoot=True, runAsUser=uid, runAsGroup=uid,
                                     fsGroup=20103 if role == 'voice' else uid, fsGroupChangePolicy='OnRootMismatch',
                                     seccompProfile=dict(type='RuntimeDefault')),
                terminationGracePeriodSeconds=30, containers=[container], volumes=sources)
    if node:
        spec['nodeSelector'] = {'kubernetes.io/hostname': node}
    if role == 'controller':
        spec['initContainers'] = [dict(name='prepare', **common,
                                       command=['python3', '-I', '-B', '-c', PREPARE],
                                       volumeMounts=[dict(name='identity', mountPath='/identity', readOnly=True),
                                                     dict(name='state', mountPath='/state')])]
    return dict(replicas=0 if mode == 'staged' else 1, strategy={'type': 'Recreate'},
                revisionHistoryLimit=2, selector=dict(matchLabels=labels(role)),
                template=dict(metadata=dict(labels=labels(role)), spec=spec))


def objects(namespace, mode, node, ids):
    if mode not in ('lab','staged','private-test') or set(ids) != set(ROLES):
        raise ValueError('unknown mode or missing image')
    if not re.fullmatch('[a-z][a-z0-9-]{0,60}[a-z0-9]', namespace) or namespace.startswith('kube-'):
        raise ValueError('invalid dedicated namespace')
    if (mode == 'lab') != (namespace == 'teleagent-lab'):
        raise ValueError('use the dedicated lab namespace only for echo mode')
    if mode != 'lab' and not node:
        raise ValueError('pin the local volumes to a worker')
    if len(set(ids.values())) != len(ROLES):
        raise ValueError('duplicate image')
    result = []

    def add(version, kind, name, spec, **meta):
        result.append(dict(apiVersion=version, kind=kind, spec=spec,
                           metadata=dict(name=name, namespace=namespace, **meta)))

    for name, size in [('state','1Gi'),('inventory','64Mi')]:
        add('v1','PersistentVolumeClaim','teleagent-' + name,
            dict(accessModes=['ReadWriteOnce'], resources={'requests': {'storage': size}}),
            annotations={'kustomize.toolkit.fluxcd.io/prune':'disabled'})
    for name, ports in PORTS.items():
        target = 'controller' if name in ('status','relay') else name
        add('v1', 'Service', name, dict(type='ClusterIP', selector=labels(target), ports=[
            dict(name=proto.lower() + '-' + str(port), protocol=proto, port=port, targetPort=port)
            for proto, port in ports]))
    for role, uid in ROLES.items():
        digest = ids[role]
        if not re.fullmatch('[a-f0-9]{64}', digest):
            raise ValueError('bad image digest')
        image = 'docker.io/library/teleagent-lab-' + role + '@sha256:' + digest
        add('apps/v1', 'Deployment', role, deployment(role, uid, image, mode, node))
    # No Internet access in the lab. Only voice can open external TLS in private mode.
    add('networking.k8s.io/v1','NetworkPolicy','isolate',
        dict(podSelector={}, policyTypes=['Ingress','Egress']))
    dns = {'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name':'kube-system'}},
           'podSelector': {'matchLabels': {'k8s-app':'kube-dns'}}}
    def proxy(service):
        return {'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name':'tailscale'}},
                'podSelector': {'matchLabels': {
                    'tailscale.com/managed':'true', 'tailscale.com/parent-resource-type':'svc',
                    'tailscale.com/parent-resource-ns':namespace,
                    'tailscale.com/parent-resource':service}}}
    for role in ROLES:
        ingress, egress = [], []
        if role != 'voice' or mode != 'lab':
            egress.append(dict(to=[dns], ports=net_ports([('UDP',53),('TCP',53)])))
        for src, dst in [('pbx','controller'),('controller','voice')]:
            if src == role:
                egress.append(dict(to=[peer(dst)], ports=net_ports(PORTS[dst])))
            if dst == role:
                ingress.append({'from':[peer(src)], 'ports':net_ports(PORTS[dst])})
        if mode != 'lab':
            if role in ('pbx','controller'):
                for name in (['pbx'] if role == 'pbx' else ['status','relay']):
                    ingress.append({'from':[proxy(name)], 'ports':net_ports(PORTS[name])})
            else:
                excluded = ['0.0.0.0/8','10.0.0.0/8','100.64.0.0/10','127.0.0.0/8',
                            '169.254.0.0/16','172.16.0.0/12','192.168.0.0/16','224.0.0.0/4','240.0.0.0/4']
                egress.append({'to':[{'ipBlock':{'cidr':'0.0.0.0/0','except':excluded}}],
                               'ports':net_ports([('TCP',443)])})
        add('networking.k8s.io/v1','NetworkPolicy',role,
            dict(**peer(role), policyTypes=['Ingress','Egress'], ingress=ingress, egress=egress))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--namespace', default='teleagent')
    parser.add_argument('--mode', choices=['staged','lab','private-test'], default='staged')
    parser.add_argument('--node')
    parser.add_argument('--images', type=Path, default=Path(__file__).with_name('oci.json'))
    args = parser.parse_args()
    items = objects(args.namespace, args.mode, args.node, json.loads(args.images.read_text()))
    print(json.dumps(dict(apiVersion='v1',kind='List',items=items), indent=2))
