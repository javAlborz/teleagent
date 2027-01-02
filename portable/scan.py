"""Choose a bounded Trivy snapshot and check independent fallback evidence."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys

HOUR = timedelta(hours=1)
ROLES = ('pbx', 'controller', 'voice')


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def stamp(value):
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    require(dt.tzinfo is not None, 'missing timezone')
    return dt


def age(metadata, now):
    updated, expires = (stamp(metadata[k]) for k in ('UpdatedAt', 'NextUpdate'))
    require(metadata['Version'] == 2 and updated <= now and updated < expires, 'invalid database times or version')
    # Leave an hour for the signer and consumer. A grace scan never extends either publisher timestamp.
    require(min(updated + 72*HOUR, expires + 48*HOUR) > now + HOUR, 'database beyond grace')
    return updated, min(updated + 24*HOUR, expires) <= now + 2*HOUR


def digest(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def snapshot(folder, key, now):
    data, meta = folder/'trivy.db', folder/'metadata.json'
    require(not folder.is_symlink() and all(p.is_file() and not p.is_symlink() for p in (data, meta)),
            'invalid database snapshot')
    require(0 < meta.stat().st_size <= 4096 and 0 < data.stat().st_size <= 4*1024**3, 'bad database size')
    if key is not None:
        require(key == 'ta-db-v1-' + digest(data) + '-' + digest(meta), 'mirror integrity mismatch')
    return age(json.loads(meta.read_bytes()), now)


def select(root, key, online, now):
    """Prefer the newest usable snapshot. Only copy verified data into the isolated scanner cache."""
    choices = []
    for source, folder, expected in (
            ('publisher', root/'download/db', None),
            ('mirror', root.parent/'teleagent-vulndb/db', key)):
        if not (online if source == 'publisher' else key):
            continue
        try:
            updated, backup = snapshot(folder, expected, now)
            choices.append((updated, source, backup, folder))
        except (ValueError, KeyError, TypeError, AttributeError, OSError):
            print('Rejected database snapshot from', source, file=sys.stderr)
    require(choices, 'no usable database, release blocked')
    updated, source, backup, folder = max(choices)
    target = root/'cache/db'
    target.mkdir(mode=0o700, parents=True)
    for name in ('trivy.db', 'metadata.json'):
        shutil.copyfile(folder/name, target/name)
    print('Trivy database', source, updated.isoformat(), 'secondary required', backup, file=sys.stderr)
    return backup


def grype(report, image, now):
    """Apply the same severity threshold to all matches, including any ignored by the CLI."""
    descriptor = report['descriptor']
    db, distro, source = descriptor['db']['status'], report['distro'], report['source']
    require(descriptor['name'] == 'grype' and descriptor['version'] == '0.124.0'
            and source['type'] == 'image' and source['target']['imageID'] == image
            and distro['name'] == 'ubuntu' and distro['version'] == '24.04', 'wrong secondary scanner or image')
    built, created = stamp(db['built']), stamp(descriptor['timestamp'])
    require(db['valid'] is True and not db.get('error') and db['schemaVersion'].startswith('v6.')
            and built <= created <= now and now-built < 23*HOUR and now-created < 2*HOUR,
            'stale or invalid secondary evidence')
    ubuntu = descriptor['db']['providers']['ubuntu']
    require(stamp(ubuntu['captured']) <= built and now-stamp(ubuntu['captured']) < 48*HOUR
            and ubuntu.get('input'), 'invalid Ubuntu feed')
    for section in ('matches', 'ignoredMatches'):
        rows = report['matches'] if section == 'matches' else report.get(section, [])
        require(type(rows) is list, 'missing secondary match data')
        for match in rows:
            require(match['vulnerability']['severity'].lower() in ('negligible', 'low', 'medium', 'unknown'),
                    'secondary severity gate failed')
    return db['built'], ubuntu['input']


def finish(archive, backup, now):
    meta = json.loads(Path('cache/db/metadata.json').read_bytes())
    _, needed = age(meta, now)
    require(backup or not needed, 'secondary coverage required')
    summary = dict(sha256=digest(archive), releaseApproved=False, dbUpdated=meta['UpdatedAt'], images={})
    secondary = set()
    for role in ROLES:
        path = Path(role + '.json')
        data = json.loads(path.read_bytes())
        image = Path(role + '.digest').read_text().strip()
        require(data['Metadata']['ImageID'] == image and data['Metadata']['OS']['Family'] == 'ubuntu'
                and re.fullmatch('sha256:[0-9a-f]{64}', image), 'scanner image identity differs')
        packages, issues, secrets = set(), set(), 0
        for target in data['Results']:
            for pkg in target.get('Packages', []):
                epoch = str(pkg.get('Epoch') or 0)
                release = pkg.get('Release') or ''
                version = (epoch + ':' if epoch != '0' else '') + pkg['Version']
                packages.add((pkg['Name'], version + ('-' + release if release else '')))
            issues.update((x['Severity'], x['VulnerabilityID'], x['PkgName'], x.get('FixedVersion', ''))
                          for x in target.get('Vulnerabilities', []))
            secrets += len(target.get('Secrets', []))
        required = {'pbx': 'asterisk', 'voice': 'python3-websockets', 'controller': 'python3'}[role]
        require(required in {name for name, version in packages} and len(packages) >= 40, 'incomplete package coverage')
        if role == 'pbx':
            names = {name for name, version in packages}
            require('teleagent-asterisk-modules' in names and not names & {'asterisk-modules','liblua5.1-0'},
                    'unexpected PBX module inventory')
        if backup:
            report = json.loads(Path(role + '-grype.json').read_bytes())
            secondary.add(grype(report, image, now))
            # The signed digest of the role report covers both scanners. Never store local client configuration.
            report['descriptor'].pop('configuration', None)
            data['Grype'] = report
            path.write_text(json.dumps(data, separators=(',', ':')))
            require(path.stat().st_size <= 8*1024**2, 'oversized recovery report')
        inventory = json.dumps(sorted(packages), separators=(',', ':')).encode()
        Path(role + '-packages.json').write_bytes(inventory)
        summary['images'][role] = dict(digest=image, packages=len(packages),
                                       inventory=hashlib.sha256(inventory).hexdigest(),
                                       secrets=secrets, findings=sorted(issues))
        print(role, len(packages), 'packages,', len(issues), 'high or critical findings,', secrets, 'secrets')
        require(not issues and not secrets, 'scanner reported findings')
    require(len(secondary) == int(backup), 'inconsistent secondary database')
    if secondary:
        print('Grype independently checked all images. Database built', secondary.pop())
    Path('summary.json').write_text(json.dumps(summary, sort_keys=True, indent=2))


if __name__ == '__main__':
    now = datetime.now(timezone.utc)
    if sys.argv[1] == 'select':
        print(int(select(Path.cwd(), os.getenv('TELEAGENT_DB_CACHE_KEY', ''), sys.argv[2] == 'online', now)))
    else:
        require(sys.argv[1] == 'finish' and sys.argv[3] in ('0', '1'), 'bad scan command')
        finish(Path(sys.argv[2]), sys.argv[3] == '1', now)
