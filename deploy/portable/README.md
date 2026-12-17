# Install the portable Teleagent pilot

Both profiles run Asterisk, a controller and voice from the same three image
manifests. The phone server never needs a local coding agent or a tmux socket.
Use an empty, disposable Ubuntu 24.04 amd64 host. These builds are unsigned.
Use disposable accounts and synthetic targets. Leave an existing production
phone and its data alone.

## Docker Compose

Install Docker Engine with Compose v2, Python 3.12, OpenSSL, python3-websockets
and python3-pylibsrtp. Start from the application checkout. On a clean Docker
build machine with access to Ubuntu snapshots, run the following as a user
who already has access to that disposable Docker daemon.

```sh
export RUNNER_TEMP="$(mktemp -d)"
bash portable/build-lab.sh
sudo ./install.sh --phone --lab --bundle "$RUNNER_TEMP/lab.tar"
sudo /usr/bin/python3 -B portable/smoke.py
```

You can copy lab.tar to a second clean server with the matching checkout
and run the last two commands there. The installer checks the archive
digest and all three image IDs, refuses existing installations and never
pulls a replacement image. A digest check detects drift. It does not sign
the software. Docker's classic store reports the pinned configuration ID.
With Docker's containerd store the installer checks both the manifest ID
and its OCI descriptor. A wrong role, platform or descriptor stops the
installation. Calling install.sh with no arguments keeps the original CLI
installer behavior.

For private development on a clean server, first follow the
[network prerequisites](../../portable/README.md#private-development-test).
Use `--private-test` in place of `--lab`. The operator reads the disposable
provider key at a hidden prompt. Use a fresh Linphone profile. Never paste
a password, key or pairing token into a shell command. Use the
[local recovery commands](../../portable/README.md) for this profile.

## Separate Linux agent machine

The owner can install a user service that reports only status. Install
Python 3.12, python3-websockets and optional tmux. Use an existing project
directory in the owner's home. The pairing prompt accepts the five-minute
invitation from the phone's status endpoint.

```sh
./install.sh --agent --workspace "$HOME/projects" --tmux --pair
```

For Compose, issue the invitation privately with
`sudo portable/teleagent bridge invite`. Unpaired installation without
`--pair` prints the pairing command. A status client cannot read replies or
send instructions. Those operations require a separately provisioned
[native session broker and relay](BROKER.md). The optional package uses a
locked npm install and needs Node 24 only on that agent machine.

## Kubernetes

Use one worker for all three workloads. The cluster needs a default storage
class that supports two same-node ReadWriteOnce claims, enforced network
policies and cluster DNS. The sample targets K3s with the Tailscale operator
in its own namespace. Use a new dedicated namespace with the restricted
Pod Security profile. First render the stopped profile and review it in
your normal deployment system.

```sh
python3 -I -B deploy/portable/manifests.py --node "$WORKER" > phone.json
kubectl --context="$CONTEXT" diff -f phone.json
```

The default namespace is teleagent. The stopped profile has zero replicas,
internal Services only, no Secrets and no active ingress. Pending local
claims are expected until the controller and voice are scheduled. The
portable application does not require Flux. GitOps users can split the
List into YAML documents and retain the same objects.

1. Import the verified images.tar member from the matching lab.tar on the
   chosen worker. Check both manifest and config IDs using the
   [disposable K3s test](check-k3s.sh) as a reference. Never run the whole
   test script on a persistent machine. Image pulls are disabled.
2. Arrange separate private TCP/UDP Service proxies for pbx, status and
   optionally relay. Restrict the PBX to the test handset on TCP 5061 and
   UDP 18000 through 18009. Restrict status and relay to the test agent host
   on TCP 9443 and 9445. Never expose controller or voice. Confirm effective
   access from a denied source too. Check the proxy labels against the
   NetworkPolicy selectors before proceeding.
3. Issue a valid TLS chain and private key for the PBX proxy DNS identity.
   On the operator machine use an absolute private directory with mode
   0700 containing sip.crt and sip.key with mode 0600. The DNS name must
   resolve to the PBX proxy tailnet IP. Generate new identity files locally.

```sh
python3 -I -B deploy/portable/seed.py "$PRIVATE/new" "$PBX_IP" \
  --identity "$PRIVATE/tls" --name "$PBX_NAME"
```

4. Provision the contents of the new pbx, controller and voice subdirectories
   as three separate Secrets named teleagent-pbx, teleagent-controller and
   teleagent-voice, respectively. Use a trusted secret manager. Keep the
   device directory private on the operator machine. Keep every generated
   file out of Git. The controller refreshes the identity files at startup.
   Recreate pods after changing Secrets.
5. For a private, disposable test only, render the profile again with
   `--mode private-test`. Review the diff before starting one replica of
   each role. Wait for healthy deployments and test the actual service
   links. Kubernetes readiness alone does not establish a working call.
6. Run the operator from a private terminal. For provisioning, use a
   Tailscale-connected operator with qrencode and certificate issuance.
   Allow the handset to reach that operator's TCP 9444 only for setup.
   The one-use download points Linphone at the PBX proxy.

```sh
python3 -I -B deploy/portable/cluster.py --context "$CONTEXT" doctor
python3 -I -B deploy/portable/cluster.py --context "$CONTEXT" invite status
python3 -I -B deploy/portable/cluster.py provision --device "$PRIVATE/new/device"
python3 -I -B deploy/portable/cluster.py --context "$CONTEXT" checkpoint
```

The checkpoint writes an explicit SQLite backup to the controller volume
and verifies a restore in memory. It does not leave the worker, include
credentials or survive loss of that volume. Preserve the newest dispatch
ledger and lock state. Never replace live state with an older snapshot
without offline reconciliation. A missing worker needs local recovery.
To stop the test, revoke pairing, close both proxy routes and restore the
stopped profile. Keep the claims. Never run two controllers against one ledger.
