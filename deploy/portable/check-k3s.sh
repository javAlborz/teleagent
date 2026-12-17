#!/bin/bash
# New, single-use GitHub VM only. No cluster credentials or external endpoints.
set -euo pipefail
[[ $RUNNER_ENVIRONMENT == github-hosted && $GITHUB_REPOSITORY_ID == 1205004484 ]]
[[ ! -e /etc/rancher/k3s && ! -e /var/lib/rancher/k3s && ! -e $HOME/.kube/config ]]
umask 077
work=$(mktemp -d)
archive=$(realpath "$1")
src=$(realpath deploy/portable)
sudo apt-get install -y --no-install-recommends python3-pylibsrtp python3-websockets
curl -fsSL --proto '=https' --proto-redir '=https' --retry 3 --max-time 180 \
  'https://github.com/k3s-io/k3s/releases/download/v1.34.7%2Bk3s1/k3s' > "$work/k3s"
echo "5a27269878423dc3742977826ad975de106211b0526ce676f803fb2a53d2cb4f  $work/k3s" | sha256sum --check
chmod 700 "$work/k3s"
sudo systemd-run --unit=teleagent-lab-cluster --property=RuntimeMaxSec=850 \
    "$work/k3s" server --disable=traefik,servicelb,metrics-server \
    --node-name=pilot --write-kubeconfig-mode=600
k() { sudo "$work/k3s" kubectl --namespace=teleagent-lab "$@"; }
finish() {
    code=$?
    if (( code )); then
        k get pods,pvc,service,endpointslice -o wide || true
        k get events --sort-by=.lastTimestamp |tail -18 || true
        for role in pbx voice controller; do k logs deployment/"$role" --tail=15 || true; done
    fi
    sudo systemctl stop teleagent-lab-cluster
    exit "$code"
}
trap finish EXIT
for n in {1..100}; do
    if k get nodes --no-headers 2>/dev/null |grep -q ' Ready '; then break; fi
    sleep 2
done
k get nodes
for addon in coredns local-path-provisioner; do
    sudo "$work/k3s" kubectl -n kube-system wait --for=create deployment/"$addon" --timeout=100s
    sudo "$work/k3s" kubectl -n kube-system rollout status deployment/"$addon" --timeout=100s
done
k create namespace teleagent-lab
k label namespace teleagent-lab pod-security.kubernetes.io/enforce=restricted
tar -xOf "$archive" images.tar | sudo "$work/k3s" ctr images import -
for role in pbx controller voice; do
    digest=$(jq -er --arg r "$role" '.[$r]' "$src/images.json")
    name=docker.io/library/teleagent-lab-$role
    ref="$name@sha256:$(jq -er --arg r "$role" '.[$r]' "$src/oci.json")"
    if ! sudo "$work/k3s" crictl inspecti "$ref" >/dev/null 2>&1; then
        sudo "$work/k3s" ctr images tag "$name:1" "$ref"
    fi
    sudo "$work/k3s" crictl inspecti "$ref" |jq -e --arg d "sha256:$digest" '.status.id==$d'
done
/usr/bin/python3 -I -B "$src/manifests.py" --mode lab --namespace teleagent-lab --node pilot > "$work/spec.json"
k apply -f "$work/spec.json"
ip=$(k get service pbx -o jsonpath='{.spec.clusterIP}')
/usr/bin/python3 -I -B "$src/seed.py" "$work/config" "$ip" --lab
for role in pbx controller voice; do
    k create secret generic "teleagent-$role" --from-file="$work/config/$role"
done
cp "$work/config/device/password" "$work/config/password"
ln -s pbx "$work/config/private"
ready() {
    for role in controller voice pbx; do k rollout status deploy/"$role" --timeout=120s; done
    # Rollout completion precedes service endpoint convergence. Exercise both
    # application links from the real restricted pods before making any calls.
    for n in {1..30}; do
        if k exec deploy/pbx -- /bin/bash -ec 'exec 3<>/dev/tcp/controller/9091' &&
           k exec deploy/controller -c controller -- python3 -c 'import socket; socket.create_connection(("voice",9092),2).close()'; then
            return 0
        fi
        sleep 2
    done
    echo 'Media services did not become reachable' >&2
    return 1
}
dial() {
    /usr/bin/python3 -I -B - "$work/config" "$ip" "$1" <<'PY'
import sys,pathlib
sys.path.insert(0, str(pathlib.Path.cwd()/'portable'))
import smoke
smoke.ROOT = pathlib.Path(sys.argv[1])
smoke.HOST = sys.argv[2]
smoke.handset(sys.argv[3], routed=True)
PY
}
ready
dial 7
context=$(k config current-context)
ln -s "$work/k3s" "$work/kubectl"
sudo env PATH="$work:/usr/bin:/bin" KUBECONFIG=/etc/rancher/k3s/k3s.yaml /usr/bin/python3 -I -B "$src/cluster.py" \
    --context "$context" --namespace teleagent-lab checkpoint
k exec deploy/controller -c controller -- python3 -c 'from pathlib import Path; assert Path("/state/phone.db").stat().st_size; Path("/state/probe").write_text("ok")'
k exec deploy/voice -- python3 -c 'from pathlib import Path; assert not Path("/state/phone.db").exists()'
k rollout restart deploy/controller deploy/pbx deploy/voice
ready
k exec deploy/controller -c controller -- python3 -c 'from pathlib import Path; assert Path("/state/probe").read_text()=="ok"'
k exec deploy/controller -c controller -- python3 -c 'from pathlib import Path; assert len(list(Path("/state").glob("checkpoint-*/phone.db")))==1'
dial 77
echo 'PASS Kubernetes SIP, SRTP, replacement and PVC retention'
