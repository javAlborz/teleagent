#!/usr/bin/env bash
# Produce unsigned, disposable test inputs. Never publish to a registry.
set -euo pipefail
cd "$(dirname "$0")"
out=$(mktemp -d)
mkdir "$out/debs"
for target in pbx voice controller; do
    docker build --target "$target" -t "teleagent-lab-$target:1" .
done
docker save teleagent-lab-pbx:1 teleagent-lab-voice:1 teleagent-lab-controller:1 > "$out/images.tar"
docker run --rm -v "$out/debs:/out" "$(awk 'NR==1 {print $2}' Dockerfile)" bash -ec '
    apt-get update
    apt-get --download-only --no-install-recommends -y install docker.io docker-compose-v2 python3-websockets qrencode
    cp /var/cache/apt/archives/*.deb /out/
'
tar -cf "$RUNNER_TEMP/lab.tar" -C "$out" images.tar debs
sha256sum "$RUNNER_TEMP/lab.tar"
