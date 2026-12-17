# Native agent host package

Run `./install.sh --broker "$HOME/teleagent-broker-stage"` as the Linux owner
of the native agents on a clean test host with Node 24, npm and the build
tools for native modules. The builder collects the broker module graph,
installs locked production dependencies, checks SQLite, and stages the relay.
It binds admission to the building user's systemd slice and the broker data
volume. Never copy a built package to a different owner or architecture.

The status bridge is independent. A local status observation cannot enroll
a session, approve a prompt or authorize delivery. The optional broker holds
an exact catalog. It runs with the owner's UID. Its socket is accessible
only to root and the dedicated relay group. Never add general users to that
group. Keep this package off hosts with an existing phone controller.

## Before activating a private test

1. Review the package on a clean host. Install the broker module directories
   under /opt/teleagent-broker and the relay modules under
   /opt/teleagent-session-relay. Code and parent paths must be root-owned
   and unwritable by the owner. Use a root-owned Node 24 at /usr/bin/node.
2. Provision the teleagent-control system group, tmpfiles fragment, socket
   and service units in the standard systemd locations. Supply a dedicated
   mount at /var/lib/teleagent-owner-session, mode 0700 owned by the agent
   owner. Set finite CPU, memory and task ceilings on that owner's user slice.
   The package checks those limits and rejects an unbounded pool.
3. Independently provision the protected owner authority and exact catalog.
   The authority needs three distinct Ed25519 public keys in epoch.json
   under /etc/teleagent/owner-authority. No signing key belongs on this
   broker. Match the root-owned, read-only ENABLE file to that authority's
   epoch. Use the reviewed owner-session-catalog.js validator for the
   root-owned catalog at /etc/teleagent/owner-session/catalog.json. Supply
   exclusion roots and exact PID, boot, socket, executable and native session
   identities. Recheck all bindings when native agents restart.
4. Only after host admission, use a dedicated relay invitation and pair in a
   private terminal. The relay uses a separate credential under
   /etc/teleagent-session-relay. It also requires an explicit active file
   and a valid broker socket. Keep both services disabled until reviewed.
   Exercise read, delivery, ambiguous disconnect and emergency lock against
   a disposable native session first.

Installation does not create an authority, infer writable identities or
enable a service. Preserve the controller lock and delivery ledger during
recovery. Native instructions use the agent's existing permissions.
