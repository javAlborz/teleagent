#!/usr/bin/env bash
# Development evidence only. Signed production decisions belong to the authority.
set -euo pipefail
test "$#" = 1
archive=$(realpath "$1")
out="$RUNNER_TEMP/portable-audit"
mkdir -m 0700 "$out"
cd "$out"
curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --retry 3 --max-time 180 --output trivy.tar.gz \
    https://github.com/aquasecurity/trivy/releases/download/v0.72.0/trivy_0.72.0_Linux-64bit.tar.gz
echo 'bbb64b9695866ce4a7a8f5c9592002c5961cab378577fa3f8a040df362b9b2ea  trivy.tar.gz' | sha256sum --check
tar -xOzf trivy.tar.gz trivy > trivy
echo '0e69edd134a3c338baa1a6806920773615d682b18cbc6a0cba2a3b658ef9b63e  trivy' | sha256sum --check
chmod 0700 trivy
./trivy image --download-db-only --cache-dir "$out/cache" --disable-telemetry --no-progress
tar -xOf "$archive" images.tar > images.tar
docker load -i images.tar
for role in pbx voice controller; do
    tag="teleagent-lab-$role:1"
    docker image inspect --format '{{.Id}}' "$tag" > "$role.digest"
    ./trivy image --scanners vuln,secret --severity HIGH,CRITICAL --offline-scan \
        --image-src docker --skip-db-update --skip-java-db-update --skip-check-update \
        --disable-telemetry --cache-dir "$out/cache" --format json --list-all-pkgs \
        --no-progress --output "$role.json" "$tag"
done
python3 -I - "$archive" <<'PY'
import datetime, hashlib, json, pathlib, sys
p = pathlib.Path
metadata = json.loads(p('cache/db/metadata.json').read_bytes())
expires = datetime.datetime.fromisoformat(metadata['NextUpdate'].replace('Z','+00:00'))
if expires <= datetime.datetime.now(datetime.timezone.utc):
    raise SystemExit('scanner database expired')
with open(sys.argv[1], 'rb') as f:
    summary = {'sha256':hashlib.file_digest(f, 'sha256').hexdigest(),
               'releaseApproved':False, 'dbUpdated':metadata['UpdatedAt'], 'images':{}}
for role in ('pbx','voice','controller'):
    data = json.loads(p(role+'.json').read_bytes())
    image = p(role+'.digest').read_text().strip()
    if data['Metadata']['ImageID'] != image or data['Metadata']['OS']['Family'] != 'ubuntu':
        raise SystemExit('scanner image identity differs')
    packages, issues, secrets = set(), set(), 0
    for target in data['Results']:
        for pkg in target.get('Packages', []):
            epoch = str(pkg.get('Epoch') or 0)
            release = pkg.get('Release') or ''
            version = (epoch + ':' if epoch != '0' else '') + pkg['Version']
            packages.add((pkg['Name'], version + ('-' + release if release else '')))
        issues.update((x['Severity'],x['VulnerabilityID'],x['PkgName'],x.get('FixedVersion',''))
                      for x in target.get('Vulnerabilities', []))
        secrets += len(target.get('Secrets', []))
    required = {'pbx':'asterisk','voice':'python3-websockets','controller':'python3'}[role]
    if required not in {name for name,version in packages} or len(packages) < 40:
        raise SystemExit('incomplete package coverage')
    if role == 'pbx':
        names = {name for name,version in packages}
        if 'teleagent-asterisk-modules' not in names or names & {'asterisk-modules','liblua5.1-0'}:
            raise SystemExit('unexpected PBX module inventory')
    inventory = json.dumps(sorted(packages),separators=(',',':')).encode()
    p(role+'-packages.json').write_bytes(inventory)
    summary['images'][role] = dict(digest=image, packages=len(packages),
        inventory=hashlib.sha256(inventory).hexdigest(), secrets=secrets, findings=sorted(issues))
    print(role, len(packages), 'packages,', len(issues), 'high or critical findings,', secrets, 'secrets')
    for issue in sorted(issues)[:10]:
        print(*issue)
p('summary.json').write_text(json.dumps(summary, sort_keys=True, indent=2))
PY
