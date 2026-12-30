#!/bin/bash
# Keep the signed Ubuntu binaries, original source/version and license. Install
# a distinctly named subset with no Lua dialplan or Lua runtime dependency.
# Only the two AudioSocket modules are built here. See audiosocket/README.md.
set -euo pipefail
export SOURCE_DATE_EPOCH=1797408000
cd /tmp
apt-get download asterisk-modules
set -- asterisk-modules_*.deb
[[ $# == 1 ]]
echo "d17524a4ab9a813849fc0db39a5c34ba46374eccc1a98ba07c370aa8eb6da266  $1" | sha256sum --check
version=$(dpkg-deb -f "$1" Version)
dpkg-deb -R "$1" subset
cd subset
[[ $(ls DEBIAN) == $'control\nmd5sums' ]]
grep -Fx 'Source: asterisk' DEBIAN/control
modules=usr/lib/x86_64-linux-gnu/asterisk/modules
[[ $(grep -al 'liblua5' "$modules"/*.so) == "$modules/pbx_lua.so" ]]
grep -Fx 'autoload=no' /opt/modules.conf
for file in "$modules"/*.so; do
    if ! grep -Fxq "load=$(basename "$file")" /opt/modules.conf; then
        rm -- "$file"
    fi
done
[[ ! -e "$modules/pbx_lua.so" ]]
install -m 0644 /opt/audiosocket/{res,chan}_audiosocket.so "$modules/"
[[ $(find "$modules" -name '*.so' | wc -l) == $(grep -c '^load=' /opt/modules.conf) ]]
sed -i -e 's/^Package: asterisk-modules$/Package: teleagent-asterisk-modules/' \
       -e '/^Depends:/s/, liblua5.1-0,/,/' \
       -e '/^Installed-Size:/d' \
       -e "/^Version:/a Provides: asterisk-modules (= $version)\nConflicts: asterisk-modules" \
       -e 's/^Description: .*/Description: Teleagent subset of Ubuntu Asterisk modules/' DEBIAN/control
if grep -q 'liblua' DEBIAN/control; then exit 1; fi
if [[ -d usr/share/doc/asterisk-modules || -L usr/share/doc/asterisk-modules ]]; then
    mv usr/share/doc/asterisk-modules usr/share/doc/teleagent-asterisk-modules
fi
find usr -type f -print0 | LC_ALL=C sort -z | xargs -0 md5sum > DEBIAN/md5sums
cd ..
dpkg-deb --build --root-owner-group subset subset.deb
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends asterisk ./subset.deb
dpkg-query -W teleagent-asterisk-modules
# A provided virtual package can appear in dpkg's database without an
# installed version. Check both actual install status and the filesystem.
dpkg-query -W -f='${Package} ${db:Status-Status}\n' > package-status
if grep -Eq '^(asterisk-modules|liblua5\.1-0) installed$' package-status; then exit 1; fi
[[ ! -e "/$modules/pbx_lua.so" ]]
[[ -z $(find /usr/lib -name 'liblua5.1.so*' -print -quit) ]]
apt-get check
rm -rf -- subset subset.deb "$1" package-status
