# Portable status phone pilot

This is an unsigned development profile for a new, dedicated Ubuntu 24.04
amd64 VM. Keep existing installations on their signed release. The pilot has
no import path for their credentials, state, conversations or instructions.

Asterisk authenticates one SIP handset on extension 7. It passes 8 kHz PCM
directly to the voice service over a private [AudioSocket](https://docs.asterisk.org/Configuration/Channel-Drivers/AudioSocket/)
network. A third container verifies status updates. Only the voice service can
read the Realtime key, only Asterisk receives the SIP password and only the
controller can update the inventory. No container mounts the Docker socket,
a home directory or a native agent socket. The server requires no agent CLI.

The Linux bridge connects outbound. It can run on a different machine. It
observes existing processes, never starts a session and accepts no remote
commands. The optional tmux view and the native sessions can describe the
same work. The phone lists them separately by number. An observation can
contain only a pseudonymous ID, provider, source, status and unread bit.
Session titles, paths, prompts, scrollback and history stay on the agent host.
A snapshot expires after 35 seconds. If the bridge stops, status becomes
unavailable. The phone cannot read messages, send instructions, answer
approvals, resume on 77 or manage jobs. Use hangup to end the call.

## Try it without a phone or account

Use a fresh disposable VM with Docker Engine, Compose v2, Python 3.12,
OpenSSL, python3-websockets and the reviewed source. Run from this directory.
The build fetches packages and images. The loopback test uses synthetic
credentials, no model, no carrier, no tailnet and no paid audio. Allow a
few GiB of free space for the build cache. The operator requires local root
on the dedicated server. Commands assume the default rootful Docker daemon
without user namespace remapping.

```sh
RUNNER_TEMP="$(mktemp -d)" bash build-lab.sh
sudo ./teleagent install --lab
sudo ./teleagent doctor
sudo python3 -B smoke.py
```

The test authenticates with a synthetic bridge, publishes one status, revokes
it and checks an authenticated echo call. The test refuses private voice mode.
Run it only on a fresh lab where losing the synthetic pairing is acceptable.

For an air-gapped trial, put the contents of the resulting unsigned lab.tar,
the matching portable directory and a copy of trial.sh at the top level of a
single tar. Verify the transferred archive against a separately recorded
SHA256. Extract it in a fresh offline guest and run `bash trial.sh` as root.
The script trusts the local package files and runs a destructive restore
exercise in this guest. Never run it on a persistent server. No local mirror,
DNS or default route is needed. A digest check detects transfer corruption.
It cannot establish release authorization.

## Private development test

Use only a dedicated test tailnet and disposable credentials. Test this with
a new Linphone profile. Provisioning writes the first account and default
proxy. The generated password is shared by that one device. An invitation
or QR code is a temporary secret. Keep both out of recordings and logs.

1. Restrict connectivity to the test devices. Only the test handset should
   reach UDP 5060, UDP 18000–18009 and TCP 9444 on the server's Tailscale
   IPv4 address. Allow only the bridge host on TCP 9443. Verify effective
   reachability before adding credentials. SIP and RTP rely on the private
   tunnel in this pilot. Do not expose them through public forwarding.
2. Install Tailscale and qrencode. Join the server, handset and bridge host
   to the test tailnet. Enable MagicDNS and Tailscale HTTPS certificates for
   QR setup. Requesting a certificate can disclose the server DNS name via
   public certificate transparency logs.
3. Build the three images on a fresh test VM as above. Use `sudo ./teleagent install`
   in place of the loopback installation. Enter the test Realtime API key
   at the hidden prompt. A call sends audio and the current numbered status
   report to [OpenAI Realtime](https://developers.openai.com/api/docs/guides/realtime-conversations/).
   This can incur charges. The echo mode never opens that connection.
4. On the machine running the agents, keep this directory in a stable path
   with no spaces. As the agent owner, use Python 3.12 with the Ubuntu
   python3-websockets package and a running systemd user manager. Run
   `./teleagent bridge install --workspace "$HOME/projects" --tmux`.
   Repeat `--workspace` for additional personal projects. Use
   `--exclude "$HOME/projects/private"` for exceptions. Use
   `--home-session` to include only the home directory itself. A bare
   home directory cannot be selected as a recursive workspace.
5. On the server run `sudo ./teleagent bridge invite`. The invitation pins
   the server certificate and expires after five minutes. Pass it privately
   to the bridge owner.
6. On the agent machine run `./teleagent bridge pair` and paste it at the
   hidden prompt. This starts the user's service. The bridge generates its
   own key. Each TLS connection uses a fresh challenge. To revoke access
   run `sudo ./teleagent bridge revoke` on the server and stop the user
   service with `systemctl --user disable --now teleagent-status.service`.
7. On the server run `sudo ./teleagent doctor`. Confirm a fresh snapshot.
   Codex requires a live, owner-held Unix app-server listener and loaded
   interactive threads. Claude requires its owner registration and matching
   process, start time and messaging socket. A replaced executable may
   require a fresh agent process. Plain tmux panes never grant native access.
   The optional picker integration reads only metadata. Missing or older
   than 20 second picker stamps show unknown status.
8. Run `sudo ./teleagent device add` on the server. Scan the
   [Linphone provisioning](https://wiki.linphone.org/xwiki/wiki/public/view/Linphone/Remote%20Provisioning/)
   code within three minutes. The HTTPS server closes after one download.
   Repeating the command issues another URL for the same account. It does
   not revoke a lost device. Retire the test instance if a secret escapes.
9. Dial 7. Ask which agents are active and which windows need attention.
   Check the answer against a synthetic session. Interrupt playback, then
   hang up. Record audio in each direction and the handset transport
   indicators separately. Synthetic echo cannot establish these results.

## Lifecycle

The operator keeps a root-private directory under
`/var/lib/teleagent-portable-lab`. It stores unique SIP and TLS material,
the provider key, controller state, image IDs and the selected Compose
definition. Treat it and local backups as credentials. The pilot uses
schema 1 and refuses unknown versions. It cannot migrate a live deployment.
A failed first start can be retried with `sudo ./teleagent retry` after
fixing service health. Installation refuses an existing state directory.

Use `sudo ./teleagent backup` to create a private local checkpoint. Retain
the matching image IDs and local tags in Docker. The backup contains
plaintext secrets and trusted Compose files. Keep it local, root-owned and
mode 0700. It excludes pairing secrets and transient observations. Restore
only a trusted checkpoint using `sudo ./teleagent restore /absolute/path`
on a clean host with the same address and image tags. Restore generates
a fresh controller identity and requires a new pairing. The checksum list
catches accidental file corruption. It is not a signature.

For an upgrade, finish calls first and keep the handset disconnected until
checks finish. Load the reviewed lab images under the three :1 tags. Run
`sudo ./teleagent upgrade` from the matching source. The operator checks
for active channels, saves a local checkpoint, selects immutable image IDs
and waits for service health. A failed health check triggers an attempt to
restart the prior selection. Use `sudo ./teleagent rollback` for an explicit
reversal. Keep both image sets, both operator versions and the checkpoints
until the trial ends. Dispose of the VM afterward.

## Release boundary

This workflow builds unsigned trial images using the current Ubuntu package
index. It does not implement the independent release authority's pinned
offline inputs, repeat builds, scanner evidence or signing. None of these
artifacts qualifies for production installation. Before enabling a persistent
server, establish those controls, review network isolation and credential
rotation, test a real handset and establish independently authenticated
call and session identity for any future instruction path. The current
single-host production controller keeps its local socket boundary.
