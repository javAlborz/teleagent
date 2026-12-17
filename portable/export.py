"""Write deterministic, single-layer OCI images for offline lab installation.

Read Docker export streams as tar data only. Do not extract their paths on the
host. Keep package ownership, links, dpkg records and POSIX file capabilities.
"""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile

EPOCH = 1797408000
DATE = '2026-12-16T08:00:00Z'
TYPES = 'application/vnd.oci.image.'
IGNORE = {'etc/hostname', 'etc/hosts', 'etc/resolv.conf', '.dockerenv',
          'var/lib/systemd/random-seed', 'var/cache/ldconfig/aux-cache'}
ROLES = ('pbx', 'controller', 'voice')


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':')).encode()


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def entry(name, size, mode=0o644):
    header = tarfile.TarInfo(name)
    header.mtime = EPOCH
    header.mode = mode
    header.size = size
    return header


def put(archive, name, data):
    archive.addfile(entry(name, len(data)), io.BytesIO(data))


def blob(archive, media_type, data):
    if isinstance(data, Path):
        sha = digest(data)
        name = 'blobs/sha256/' + sha
        size = data.stat().st_size
        with data.open('rb') as stream:
            archive.addfile(entry(name, size), stream)
    else:
        data = canonical(data)
        sha = hashlib.sha256(data).hexdigest()
        size = len(data)
        put(archive, 'blobs/sha256/' + sha, data)
    return dict(mediaType=TYPES + media_type, digest='sha256:' + sha, size=size)


def layer(raw, output, report):
    with tarfile.open(raw, 'r:') as src, tarfile.open(output, 'w:') as dst:
        seen = set()
        for header in sorted(src, key=lambda x: (x.islnk(), x.name)):
            path = header.name
            if (path.startswith('/') or '..' in path.split('/') or path in seen
                    or not (header.isdir() or header.issym() or header.islnk() or header.isfile())):
                raise ValueError('unexpected rootfs entry')
            seen.add(path)
            if path in IGNORE or (not header.isdir() and
                    (path.startswith(('var/log/', 'var/cache/apt/')) or path.endswith('.pyc'))):
                continue
            content = src.extractfile(header) if header.isfile() else None
            header.mtime = EPOCH
            header.uname = header.gname = ''
            header.pax_headers = {k: v for k, v in header.pax_headers.items()
                                  if k not in ('mtime', 'ctime', 'atime')}
            if content:
                report[path] = hashlib.file_digest(content, 'sha256').hexdigest()
                content.seek(0)
            dst.addfile(header, content)
        if 'var/lib/dpkg/status' not in seen:
            raise ValueError('missing installed package database')


def build(directory):
    index, legacy = [], []
    with tarfile.open(directory / 'images.tar', 'w:') as out:
        put(out, 'oci-layout', canonical({'imageLayoutVersion': '1.0.0'}))
        for role in ROLES:
            tag = f'teleagent-lab-{role}:1'
            inspect = json.loads(subprocess.check_output(['docker', 'image', 'inspect', tag]))[0]
            if (inspect['Architecture'], inspect['Os']) != ('amd64', 'linux'):
                raise ValueError('unexpected platform')
            process = subprocess.check_output(['docker', 'create', tag], text=True).strip()
            raw, normalized = directory / 'raw.tar', directory / 'layer.tar'
            try:
                subprocess.run(['docker', 'export', '-o', raw, process], check=True)
            finally:
                subprocess.run(['docker', 'rm', process], check=True)
            report = {}
            layer(raw, normalized, report)
            (directory / f'{role}-files.json').write_bytes(canonical(report))
            root = blob(out, 'layer.v1.tar', normalized)
            config = {k: inspect['Config'][k] for k in ('User', 'Entrypoint', 'Env', 'WorkingDir')
                      if inspect['Config'].get(k)}
            image = blob(out, 'config.v1+json', {
                'architecture': 'amd64', 'os': 'linux', 'created': DATE, 'config': config,
                'rootfs': {'type': 'layers', 'diff_ids': [root['digest']]},
                'history': [{'created': DATE, 'created_by': 'Teleagent portable snapshot'}]})
            manifest = blob(out, 'manifest.v1+json', {
                'schemaVersion': 2, 'mediaType': TYPES + 'manifest.v1+json',
                'config': image, 'layers': [root]})
            manifest['annotations'] = {'org.opencontainers.image.ref.name': tag,
                                       'io.containerd.image.name': 'docker.io/library/' + tag}
            manifest['platform'] = {'architecture': 'amd64', 'os': 'linux'}
            index.append(manifest)
            legacy.append({'Config': 'blobs/sha256/' + image['digest'][7:], 'RepoTags': [tag],
                           'Layers': ['blobs/sha256/' + root['digest'][7:]]})
            print(role, 'image', image['digest'], 'manifest', manifest['digest'], 'layer', root['digest'])
        put(out, 'index.json', canonical(dict(schemaVersion=2, mediaType=TYPES + 'index.v1+json',
                                               manifests=index)))
        put(out, 'manifest.json', canonical(legacy))


if __name__ == '__main__':
    build(Path(sys.argv[1]))
