#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -n ${PHONE_INSTALL_ARCHIVE:-} ]]; then
  setup=(./install.sh --phone --lab --bundle "$PHONE_INSTALL_ARCHIVE")
else
  setup=(portable/teleagent install --lab)
fi
sudo "${setup[@]}" || {
  sudo docker ps -a
  sudo docker logs teleagent-portable-lab-pbx-1 2>&1 | tail -65
  exit 1
}
sudo portable/teleagent doctor
sudo /usr/bin/python3 -B portable/smoke.py || { sudo docker logs teleagent-portable-lab-pbx-1 2>&1 | tail -35; exit 1; }
sudo portable/teleagent upgrade
sudo portable/teleagent rollback
sudo /usr/bin/python3 -B portable/recovery_test.py
