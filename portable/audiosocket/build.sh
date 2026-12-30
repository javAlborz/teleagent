#!/bin/bash
# Build the two AudioSocket modules against the headers of Ubuntu's Asterisk.
# Only the headers are taken from asterisk-dev. Installed, it needs 46 more packages.
set -euo pipefail
cd /src
# An offline build finds the package in the apt cache.
cp /var/cache/apt/archives/asterisk-dev_*.deb . 2>/dev/null || apt-get download asterisk-dev
set -- asterisk-dev_*.deb
[[ $# == 1 ]]
echo "2ab1512b980585799e6c3fe5a622f18519b112a68eb422eaaed2e57647f1a07c  $1" | sha256sum --check
dpkg-deb -x "$1" ubuntu
for module in res_audiosocket chan_audiosocket; do
    gcc -O2 -g0 -Wall -Werror -fPIC -shared -pthread -D_GNU_SOURCE -I/src -I/src/ubuntu/usr/include \
        -DAST_MODULE="\"$module\"" -DAST_MODULE_SELF_SYM="__internal_${module}_self" -o "$module.so" "$module.c"
done
