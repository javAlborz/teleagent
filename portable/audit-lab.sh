#!/usr/bin/env bash
# Development evidence only. Signed production decisions belong to the authority.
set -euo pipefail
test "$#" = 1
scan=$(realpath "$(dirname "$0")/scan.py")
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
origin=online
./trivy image --download-db-only --cache-dir "$out/download" --disable-telemetry --no-progress || origin=offline
secondary=$(python3 -IB "$scan" select "$origin")
if [[ "$secondary" == 1 ]]; then
    curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
        --retry 3 --max-time 180 --output grype.tar.gz \
        https://github.com/anchore/grype/releases/download/v0.124.0/grype_0.124.0_linux_amd64.tar.gz
    echo 'eac3d7bfde660dcf286c32da3e470e1dd957fe5fe31bf4b32967587b35fb28fe  grype.tar.gz' | sha256sum --check
    tar -xOzf grype.tar.gz grype > grype
    chmod 0700 grype
    export GRYPE_DB_CACHE_DIR="$out/grype-db" GRYPE_CHECK_FOR_APP_UPDATE=false GRYPE_TIMESTAMP=true
    export GRYPE_DB_VALIDATE_AGE=true GRYPE_DB_MAX_ALLOWED_BUILT_AGE=24h GRYPE_DB_VALIDATE_BY_HASH_ON_START=true
    ./grype db update
    export GRYPE_DB_AUTO_UPDATE=false
    ./grype db status -o json | jq -e '.valid == true'
fi
tar -xOf "$archive" images.tar > images.tar
docker load -i images.tar
for role in pbx voice controller; do
    tag="teleagent-lab-$role:1"
    docker image inspect --format '{{.Id}}' "$tag" > "$role.digest"
    ./trivy image --scanners vuln,secret --severity HIGH,CRITICAL --offline-scan \
        --image-src docker --skip-db-update --skip-java-db-update --skip-check-update \
        --disable-telemetry --cache-dir "$out/cache" --format json --list-all-pkgs \
        --no-progress --output "$role.json" "$tag"
    if [[ "$secondary" == 1 ]]; then
        ./grype "docker:$tag" --fail-on high -o json > "$role-grype.json" || {
            jq -r '[.matches[] | select(.vulnerability.severity=="High" or .vulnerability.severity=="Critical")
                    | [.vulnerability.severity,.vulnerability.id,.artifact.name,.artifact.version]] | unique[] | @tsv' "$role-grype.json"
            exit 1
        }
    fi
done
python3 -IB "$scan" finish "$archive" "$secondary"
