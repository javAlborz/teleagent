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
if [[ -n ${PILOT_CHECK:-} ]]; then bash ./check-lab.sh; fi
docker save teleagent-lab-pbx:1 teleagent-lab-voice:1 teleagent-lab-controller:1 > "$out/images.tar"
docker run --rm -v "$out/debs:/out" teleagent-lab-python:1 bash -ec '
    apt-get --download-only --no-install-recommends -y install docker.io docker-compose-v2 python3-websockets python3-pylibsrtp qrencode
    cp /var/cache/apt/archives/*.deb /out/
'
tar -cf "$RUNNER_TEMP/lab.tar" -C "$out" images.tar debs
sha256sum "$RUNNER_TEMP/lab.tar"
