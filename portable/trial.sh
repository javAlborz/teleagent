#!/usr/bin/env bash
# Disposable offline Ubuntu 24.04 amd64 guest, synthetic inputs only.
set -euo pipefail
[[ $(id -u) == 0 && $(uname -m) == x86_64 && $(ls /sys/class/net) == lo ]]
[[ -d debs && -f images.tar && ! -e /var/lib/teleagent-portable-lab ]]
export DEBIAN_FRONTEND=noninteractive
# Resolve dependencies in the guest against the packages in the checked tar.
for package in debs/*.deb; do
    dpkg-deb -f "$package"
    printf 'Filename: ./%s\nSize: %s\nSHA256: %s\n\n' "$package" \
        "$(stat -c %s "$package")" "$(sha256sum "$package" | cut -d' ' -f1)"
done > Packages
printf 'deb [trusted=yes] file:%s ./\n' "$PWD" > /tmp/portable.list
opts=(-o Dir::Etc::sourcelist=/tmp/portable.list -o Dir::Etc::sourceparts=-
      -o Acquire::Languages=none -o DPkg::Lock::Timeout=30)
apt-get "${opts[@]}" update
apt-get "${opts[@]}" install -y --no-install-recommends docker.io docker-compose-v2 python3-websockets python3-pylibsrtp qrencode
systemctl start docker
docker load -i images.tar
python3 -B -m unittest discover -s portable
portable/teleagent install --lab
portable/teleagent doctor
python3 -B portable/smoke.py
portable/teleagent upgrade
portable/teleagent rollback
python3 -B portable/recovery_test.py
