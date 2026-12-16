#!/usr/bin/env bash
# Produce unsigned, disposable test inputs. Never publish to a registry.
set -euo pipefail
cd "$(dirname "$0")"
out=$(mktemp -d)
mkdir "$out/debs" "$out/trust"
cp /etc/ssl/certs/ca-certificates.crt "$out/trust/"
for target in python pbx voice controller; do
    docker build --build-context "trust=$out/trust" --target "$target" -t "teleagent-lab-$target:1" .
done
python3 -I -B export.py "$out"
docker load -i "$out/images.tar"
if [[ -n ${PILOT_CHECK:-} ]]; then bash ./check-lab.sh; fi
cp "$out"/*-files.json "$RUNNER_TEMP/"
docker run --rm -v "$out/debs:/out" teleagent-lab-python:1 bash -ec '
    apt-get --download-only --no-install-recommends -y install docker.io docker-compose-v2 python3-websockets python3-pylibsrtp qrencode
    cp /var/cache/apt/archives/*.deb /out/
'
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime=@1797408000 \
    --mode='u=rwX,go=rX' -cf "$RUNNER_TEMP/lab.tar" -C "$out" images.tar debs
sha256sum "$RUNNER_TEMP/lab.tar"
