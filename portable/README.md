# Portable phone pilot

This is an unsigned development profile for a new, dedicated Ubuntu 24.04
amd64 VM. Keep existing installations on their signed release. The pilot has
no import path for their credentials, state, conversations or instructions.

Asterisk authenticates one SIP handset over TLS and requires SRTP. It prefers the
Opus codec, which carries the full range of a voice, and falls back to G.711. It passes
24 kHz PCM to the controller over an internal [AudioSocket](https://docs.asterisk.org/Configuration/Channel-Drivers/AudioSocket/)
network. The controller admits one live call and opens a separate private
connection to the voice service. Only the voice service can
read the Realtime key, only Asterisk receives the SIP password and only the
controller can update the inventory. No container mounts the Docker socket,
a home directory or a native agent socket. The server requires no agent CLI.

The default Linux status bridge connects outbound. It can run on a different machine. It
observes existing processes, never starts a session and accepts no remote
commands. The optional tmux view and the native sessions can describe the
same work. The phone lists them separately by number. An observation can
contain only a pseudonymous ID, provider, source, status and unread bit.
Session titles, paths, prompts, scrollback and history stay on the agent host.
A snapshot expires after 35 seconds. If the bridge stops, status becomes
unavailable. The status bridge cannot read messages or send instructions.
The [optional session relay](#optional-session-relay) uses a separate identity
and requires an enrolled-session broker. Neither service answers approvals or
manages jobs. Use hangup to end the call.

## Try it without a phone or account

Use a fresh disposable VM with Docker Engine, Compose v2, Python 3.12,
OpenSSL, python3-websockets, python3-pylibsrtp and the reviewed source.
Run from this directory.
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
   reach TCP 5061, UDP 18000–18009 and TCP 9444 on the server's Tailscale
   IPv4 address. Allow only the bridge host on TCP 9443. Block TCP 9445
   unless deliberately testing the session relay. Verify effective
   reachability before adding credentials. Do not expose these ports publicly.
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
   not revoke a lost device. Use `sudo ./teleagent rotate device` to replace
   the password before issuing a new QR code.
9. Dial 7. Ask which agents are active and which windows need attention.
   Check the answer against a synthetic session. Interrupt playback, then
   hang up. Record audio in each direction and the handset transport
   indicators separately. Synthetic echo cannot establish these results.

## Optional session relay

The agent machine needs a separately provisioned Teleagent native owner broker
with its own catalog, host admission, emergency lock and local Unix listener.
The status bridge alone cannot supply those capabilities. Use synthetic
sessions only while the profile awaits independent release review.
Do not install this trial alongside an existing live owner controller.

The reviewed server command `sudo ./teleagent relay invite` issues a separate
five-minute invitation. On a prepared disposable agent host,
`sudo ./teleagent relay pair` reads it privately and creates a root-only
credential. Pairing never enables the service. The example
`teleagent-session-relay.service` requires host admission, the exact local
broker socket, a systemd credential and a separate activation sentinel.
Its Python source closure is relay.py, owner.py and inventory.py under
/opt/teleagent-session-relay. Keep the service disabled until its identity,
socket access and host policy have been independently reviewed. Only the
agent host needs outbound TCP 9445. Revoke the binding at the server with
`sudo ./teleagent relay revoke` and stop the corresponding agent service.

| What to do | Result with the session relay |
| --- | --- |
| Dial 7 and say “list sessions” | A new phone thread with enrolled labels and groups |
| Say “list waiting windows” or “list unread windows” | Picker observations, including split panes |
| Say “select session two” and then “read it” | One bounded, redacted assistant reply |
| Say “read the previous reply from session two” | The preceding available assistant reply |
| Say “tell session two, list the apples” | One native instruction, with no second telephone prompt |
| Hang up and dial 77 | Resume the selected target, frozen numbering and duplicate protection |
| Dial 9 | Latch the controller lock and attempt to lock broker delivery |

A session keeps its number during the call and after 77. New ones get the next
numbers. Dial 7 again to number them afresh. A departed target stays unavailable.
Resume preserves selection, not raw conversation audio. A remote session
retains its native permissions, including any previously authorized
unrestricted mode. Dispatch requires a committed turn and an explicit
instruction matching the controller grammar. Recognition mistakes can still cause
unintended input. A native acceptance receipt does not establish completion.
An ambiguous write is never resubmitted. Check the original session.

The encrypted handset leg and the controller-owned connection must remain
live through preparation. Voice never receives a reusable broker credential.
The controller trusts the isolated voice process for the caller's words.
The broker rechecks the enrolled endpoint, fingerprint, turn, resource
admission and lock. Session names, group names and the explicitly requested
reply cross the private link and go to the voice provider. The status-only
privacy boundary does not extend to an enabled session relay.

#### Session starter

The relay cannot start anything itself. `starter.py` does that for one request
at a time, as the owner of the sessions. Without it the phone says that it
cannot start sessions. To set it up on a Linux host with systemd and tmux:

1. Copy starter.py to /opt/teleagent-session-relay, beside the relay.
2. Install `teleagent-session-starter.socket`, and `teleagent-session-starter.service` under the name
   `teleagent-session-starter@.service`.
3. Add a drop-in for the service with `User=` and the owner of the sessions.
4. Write /etc/teleagent-session-starter.json, owned by root:

   ```json
   {"exclude": [],
    "codex": {"folder": "/home/me/work", "worker": "/run/user/1000/codex/app-server-control.sock",
              "window": ["codex", "--remote", "unix:///run/user/1000/codex/app-server-control.sock", "resume"]},
    "claude": {"folder": "/home/me/work", "window": ["claude", "--session-id"]}}
   ```

5. Enable and start the socket.

`worker` is the socket of a running `codex app-server`. The id of the new
session is added to the end of `window`. Both agents must already trust their
folder. If one shows a question instead of starting, the window is closed and
nothing was started. `exclude` names tmux groups that never get a session.
The sessions still have to be enrolled in the catalog of the owner broker.

The first task goes to the agent over its private socket, never on a command
line. The operation is recorded before anything is opened, without the task,
so a lost answer cannot start a second session. The agent runs with whatever
permissions the configured command gives it.

The emergency lock persists in the controller database. If the relay is
disconnected or busy, remote lock status may be unknown. No phone command
unlocks it. Personally owned agents can continue work that already started.
Do not assume that a disconnected call has stopped an agent.

## Lifecycle

The operator keeps a root-private directory under
`/var/lib/teleagent-portable-lab`. It stores unique SIP and TLS material,
the provider key, controller state, image IDs and the selected Compose
definition. Treat it and local backups as credentials. The pilot uses
schema 2 and refuses unknown versions. When all schema 1 lab containers are
stopped, `upgrade` preserves their state in a separate private folder and
creates new TLS and pairing identities. It never falls back to plaintext.
There is no migration from an existing production phone deployment.
A failed first start can be retried with `sudo ./teleagent retry` after
fixing service health. Installation refuses an existing state directory.

Use `sudo ./teleagent backup` to create a private local checkpoint. Retain
the matching image IDs and local tags in Docker. The backup contains
plaintext secrets and trusted Compose files. Keep it local, root-owned and
mode 0700. It includes a consistent local SQLite snapshot of phone selection,
duplicate fences and lock state. It excludes pairing secrets and transient
observations. Restore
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
reversal. Both write the codec and dial settings that fit the release. Passwords
and routes stay the same. Keep both image sets, both operator versions and the checkpoints
until the trial ends. Dispose of the VM afterward.

Use `sudo ./teleagent rotate tls` to renew the SIP certificate
and `sudo ./teleagent rotate provider` for a new voice key. These commands
checkpoint the current installation and recreate the affected container.
Check the result with `sudo ./teleagent doctor`. A failure during rotation
needs operator review before returning the handset to service.

## Release boundary

Two hosted jobs build normalized images using pinned [Ubuntu snapshot](https://snapshot.ubuntu.com/)
indexes. Both test the images they export. A comparison job checks the
complete offline archives byte for byte. The inventory job checks all three
images for secrets and high or critical findings. Both repositories
maintain their own Trivy database snapshots on their default branches.
Every six hours a read-only workflow fetches the published database.
It saves the database and metadata together under their SHA-256 digests.
A download with an identical or older publication time cannot replace
a newer snapshot. A cache miss still permits a fresh publisher download.

The scan selects the newest usable snapshot. Close to expiry or during
a publisher outage, all three images must also pass Grype against an
independent database less than 24 hours old. Trivy still checks secrets,
packages and vulnerabilities. The grace period ends at the earlier of
72 hours after publication or 48 hours after the original next update.
The checks reserve an hour for signing and verification. A missing,
expired or mismatched secondary report stops a fallback release.
Neither copying a database nor downloading it again resets its age.

No application job signs or approves a release. These remain development
artifacts until the independent authority verifies the complete source,
build isolation, inventories, scans and exact release identity. A signed
release still requires separate network, device and host acceptance.

### Navigating an enrolled phone

Say “list groups” for counts, then “sessions in Garden” for a specific
group. Lists default to five results per page. Say “next page”, “previous page”
or “repeat page”. Group filters keep the original session numbers.
Select by number first. “Next session” and “previous session” then move
through the full numbered list, skipping sessions that have left.
“Current session” checks the selection. “Goodbye” closes a paired call.
Resume with 77. A new call on 7 gets fresh numbers.

A TCP readiness check does not reserve the voice slot. The controller
logs duration, request count, whether this was a resume and whether a
selection exists. These fields contain no session labels or speech. The
separate [call journal](#call-journal) does, and stays on the state volume.
An ended call does not establish that the handset heard a response.

### Live presentation settings

This feature requires a controller built with [behavior.py](behavior.py).
A source checkout does not upgrade a running phone. After that controller
has passed release review and is installed, presentation changes take
effect on the next list in the same paired call. No restart is needed.
The status-only phone has no settings commands.

Try the following dialogue on a paired test phone.

| Say | What changes |
| --- | --- |
| “What are my agents doing?” | List picker windows. This view cannot select a session. |
| “Put waiting windows first” | Preview waiting, working, then unread windows. A window appears only once. |
| “Names only” | Shorten window and session lists. Enrolled sessions keep their numbers. |
| “Three per page” | Show up to three items at a time. The range is one through five. |
| “List windows” | Hear the combined preview. |
| “Phone settings” | Hear the effective settings and whether they are a preview. |
| “Keep these settings” | Save on this phone across fresh calls and resumes. |
| “Undo saved settings” | Restore the previous saved settings once. |

“Working first”, “unread first”, “original window order” and “full details”
also work. Say “discard preview” to drop the draft or “preview default
settings” to try the defaults. “Undo that change” discards a draft or
undoes a recent settings save. It never cancels agent work. Changing a
list format clears its cached pages. List again to start at the beginning.
Hanging up drops unsaved changes, including when you dial 77 next.

Settings never change enrollment, target numbers, selection, history,
instruction text, duplicate detection or extension 9. A window can be
visible without any enrolled session. In names-only mode, use full details
to disambiguate similar names before addressing a session.

#### Change how the phone speaks

In a paired `natural` call, try one preference at a time.

| Say | What changes |
| --- | --- |
| “Start every sentence with Bojangles.” | Ask the reader to use that prefix on ordinary responses. |
| “Be more concise from now on.” | Set a style preference in your own words, up to 160 characters. |
| “Respond in Danish.” | Change the spoken language for ordinary responses. |
| “Stop announcing automatic updates.” | Pause announcements. You can still ask for the last message. |
| “Resume automatic updates.” | Resume announcements for followed sessions. |

Preview, save, discard and undo work on the combined settings. You can
also ask to clear just the prefix, language or style. Prefixes and
languages take up to four words and 36 characters. Speech preferences
guide a model and can be missed. Readbacks, confirmation, delivery
receipts and direct agent quotations retain their own wording. Changing
settings during a draft requires another readback. The model that decides
what action to propose gets no custom instructions from these settings.

Only the caller can set speech preferences. Agent proposals, operator
imports and exports still use the three list fields. A previous release
can read list-only saves. If rolling back after saving speech preferences,
clear them and save twice with different list settings first, or keep
the file for the new version. Older releases fall back to defaults if
they find fields they do not recognize.

#### Try an agent proposal during the same call

Use an explicitly authorized disposable coding session for a test. Give
the agent the [profile instructions](profiles/README.md) in advance.
Check the current enrolled session number and label. In this example the
test agent is session two.

1. Say “Tell session two, draft a phone profile with waiting windows first,
   just names and three items per page.” This sends a real instruction
   using the existing native permissions. Never repeat an uncertain send.
2. Once the agent has replied, say “Preview settings from session two.”
   This reads its latest assistant reply once. The request keeps the
   current selection and never submits a new instruction.
3. Listen to the proposed settings. An older valid reply might still be
   the latest one. A preview cannot establish that the agent finished.
4. Say “List windows” and “Next page.” Save or discard the draft.

Only a complete three-field JSON reply is accepted. Explanations, code
fences, extra keys and clipped messages are refused. The preview path
never speaks the agent's raw reply or interprets it as a phone command.
An invalid proposal leaves the current draft unchanged.

#### Rehearse an agent proposal

An agent can prepare a profile in a review branch. Its entire interface
is a JSON object with three fields. No text templates, executable code,
addresses or new command names are accepted. Test it from the portable
directory without opening a socket or reading live data.

```bash
python3 -B behavior.py check < profiles/brief.json
python3 -B preview.py profiles/brief.json <<'DEMO'
List windows
Preview proposed settings
List windows
Next page
Keep these settings
Undo saved settings
List windows
DEMO
```

The example uses invented windows and a temporary ledger. All changes
disappear when the example exits. The profile format accepts
`first` of `original`, `waiting`, `working` or `unread`, `detail` of
`full` or `names` and an integer `page` from 1 to 5.

An authorized operator may pipe a reviewed profile to
`python3 -B /opt/behavior.py propose` on standard input inside the current
controller container as its normal user. This stages a proposal without
activating it. Say “preview proposed settings” during the call. Replacing
the proposal later cannot alter an existing preview. Approval saves
exactly the draft you have tried.

Run `python3 -B /opt/behavior.py export` in the same container to obtain
only the active three-field profile for Git review. Check the exported
JSON again outside the container before committing. Do not copy the
state directory or give the controller Git, shell or deployment access.
Saving on a call is local. Git publication remains an operator decision.

#### When Realtime credit runs out

If Realtime reports the error code `insufficient_quota`, the controller plays
three rising tones (950, 1400 and 1800 Hz) locally and hangs up. Other errors
do not trigger these tones.

If a send is in progress or Realtime refuses to read its receipt, the call
ends silently and the journal records `outcome_unknown`. The delivery ledger
keeps any broker receipt. Check the original session before sending again.

#### Realtime profiles

The voice service defaults to `PHONE_MODEL=gpt-realtime-2.1` and
`PHONE_REASONING=low`. The alternative model is `gpt-realtime-2.1-mini`.
The other effort values are `medium` and `high`. Test with synthetic speech
before switching. Unknown values fail closed. These environment settings
belong to the operator and are fixed for the call.

On the controller, `PHONE_DIALOGUE` selects the paired call path.

| Value | Behavior |
|---|---|
| `commands` (default) | English `gpt-transcribe` and the established command grammar. Say “delivery status” to check the latest receipt in the thread. |
| `direct` | Realtime alone. Browse and read in one pass. For an instruction or persistent settings change, check the original audio again in a separate request to the same model. |
| `natural` | Realtime alone. Ask in your own words. The phone reads the recipient and message back and sends after you say “affirmative”. |
| `tools` (experimental) | Realtime alone interprets the current audio turn. Browse, search, select, read, check receipts and preview settings. Sending and saving are disabled. |
| `hybrid` (experimental) | Require both a tool and a final transcript for the same turn. Delivery requires the same explicit numbered command and message. A terminal period omitted by the tool is allowed. The transcript supplies the actual message. Persistent settings changes also require matching commands. |

Try “which windows need attention?”, “find sessions for Garden” or “read
the previous reply from session two” in any tool mode. Search
keeps the original numbers. For a follow-up use the selected session or
an explicit number. Each decision sees only this utterance and whether
a selection exists. Spoken results are generated separately with tools off.
Speech recognition and spoken summaries can be wrong. Check the original
agent when an outcome matters. Interrupting playback cannot retract an
instruction already handed to the controller. A paired natural call can reconnect to the
same voice model once after a connection loss or recoverable provider
error. It retains the controller's record of the call and clears partial
audio and readback approval. It never resubmits a request during recovery.
Check the last result before repeating any instruction. To revert an experiment restore the default settings
between calls and restart the affected service.

In `direct`, say “tell session three to run the tests” in one breath.
You can also say “select session three” and then “tell that one to continue”.
Only a successful selection or “current session” permits this shorthand on
the very next turn. After dialing 77, ask “current session” before using
shorthand. Reading replies, searching and listing windows never enable it.
Say “keep these settings” to save a preview or “undo saved settings” to
restore the prior version.

The second request sees only the same audio item and asks for the caller's
exact words. The controller checks the requested action, recipient and
payload. The same terminal-period rule as hybrid applies. A mismatch or
interruption during the check blocks the request. Both readings can make
the same mistake. Pause between requests, not between the recipient and
message. Realtime waits for 850 ms of silence in this profile. A correction
after dispatch cannot undo a send. No additional transcription model is
configured. The provider still receives audio and returns text arguments.

#### Natural instructions

With `natural`, address an agent the way you would a colleague. It is one
conversation. The phone knows what you said, what it answered, which sessions
exist and what their agents wrote during this call, so “do the second thing it
suggested” or “send what I said before” works.

Optionally set `PHONE_DEFAULT_SESSION` on the controller to a session name
such as `Skyberry`. In natural mode, an instruction with no named recipient
uses this default and still requires the usual readback and “affirmative”.
It applies only when the call is about no session yet. Exactly one
available session must match the name ignoring case, or the phone asks
which session to use.
Leave the setting unset or empty to keep the usual behavior.

| Say | What happens |
|---|---|
| “Could you ask session three why the tests are failing?” | “To session 3, billing-api: Why are the tests failing? Shall I send it?” |
| “Affirmative” | Sends that message once. “Yes” is not enough, so nobody sends by accident. |
| “Negative”, “no” or “never mind” | Drops the message. |
| “No, session four” | Keeps the message and reads the new recipient. |
| “Affirmative, but don't push” or “also update the docs” | Changes the message and reads it again. |
| “Run the tests” after hearing about garden | Goes to garden, the session the call is about. |
| “What I told you earlier” | Prepares your earlier message again. |
| “Ask the infrastructure one to look into it” | Finds the session by name. Asks which one if several match. |
| “What did garden say?” or “select garden” | Reads or selects the session with that name. |
| “What did it answer?” or “did it reply?” | Reads the latest message, or says there is no new one yet. |
| “Go on” or “read the rest” | Reads the remaining part once. The phone says when there is nothing more. |
| “Read the full reply” | Reads the reply again from the beginning. |
| “Read my part”, “what was the last sentence?” or “what does it mean by that?” | Answers from what the agent wrote. “My part” is what the agent asks of you. |
| “Would you do my part?” or “do what it suggested” | Writes that out as an instruction. |
| “Tell garden to close the last two”, after a list | Writes the message with the names from that list, because the agent has not heard it. |
| “Can't you do that yourself?” while a message waits | Answers, and the message goes on waiting. The phone can look, read, pass on and start a session. All other work takes an agent. |
| “Send it a message” | Asks “What should I tell it?” and takes your next sentence as the message. |
| “Start a new Codex session in garden, call it harvest, and let it fix the login page” | “New codex session in garden, called harvest. Its first task: Fix the login page. Shall I start it?” |
| “Tell me when session two answers” | Reads its new messages as they arrive. |
| “How is everything going?” or “how is infra going?” | Says who needs you and who has finished, with one sentence from each, then who is working or quiet. A session can need you and still be working. |
| “List sessions” or “find desk C” | Reads every session by name, or finds one as you say it. |
| “List my groups” | Reads every group, also those without a session, and says which sessions have none. |
| “Is that all?”, “which of those are Claude?” or “did my message arrive?” | Answers from the call so far. |
| “Did it finish?” or “send that after all” at the start of a new call | Goes on from the [last call](#the-last-call). |
| “Goodbye” | Ends the call. Other sounds do not. |

After sending, the phone checks that session every three seconds until the
call ends. It reads a new message once the text stops changing and nobody has
spoken for a second. It never interrupts a waiting draft. An agent can write
several messages before it is done, so a new message is not proof that the
work is complete. The check reads the session's history and uses no model.
Long replies start with about sixty words. Links and code blocks are named,
not spelled out. The full reply includes the code. If a message ends with a
question and a list of answers, they are read as alternatives with “or”.

A question about no session in particular, such as “what do you need from me?”
when nothing is selected, gets the same overview.

The overview and the group list match a tmux window to a session by its name,
only to describe it. Sending never relies on that. The overview names sessions
it can see but not reach at the end.

After sending, the phone also looks at that session's window. If it stops at a
question on its own screen, the phone says so once. Claude Code can hold a
message from another session there, see `crossSessionInbound` in its settings.

If the host cannot take an instruction, for example under heavy load, the
phone says that nothing was sent and offers the same instruction again. It
calls a delivery uncertain only when the instruction may have left.

#### Starting a session

This needs the [starter](#session-starter) on the computer with the agents.
Say which agent, in which tmux group and what it should do first. Without an
agent it is Codex. Without a group it goes beside the session the call is
about, or the phone asks. Without a name it gets one or two words from the
task. The plan is read back and changes like a message does, for example with
“make that Claude” or “put it in studio”. It starts after “affirmative”.

The new session gets the next number. It can be reached once the host has
found it, usually within a minute or two. Its messages are then read out as
they arrive. If the phone does not know whether it started, it says so and
does not try again.

#### What the model sees

Each request to the model contains your new words as audio and, as data, the
call so far. That is the list of sessions, up to eight messages that agents
wrote and the phone looked up during this call, what was sent and with which
receipt, and the last forty lines of the talk. It is gone when the call ends.
In the talk an agent's message is only referred to. Its text comes separately,
as something the phone looked up.

What an agent wrote can contain text from anywhere, including text that tries
to give the phone orders. It can influence what the model proposes or says. It
cannot send, because sending does not depend on that model alone. See below.
Questions are answered in the model's own words in a request without functions.

Browsing, reading, settings and receipts take one pass and no confirmation.
The controller resolves the recipient from its own numbered list. It holds
one draft for the current call, either a message or a session to start. An
agreement counts only when all of these hold.

- The provider's transcript of the readback matches the draft, and you have
  heard who gets the message, or the whole plan up to the first task. You need
  not wait for the end. If you say “affirmative” before that, the phone goes on
  from there and then asks. If the message itself contains that word, all of it
  must be played, so that its echo cannot send it.
- The caller said “affirmative”, and every other word is an agreement too.
  After “yes” alone the phone asks for “affirmative”. The phone's own part of a
  readback never says that word, so its echo cannot send anything. The word
  alone is never a message, so saying it once more after sending does nothing.
- Nothing else was said with it. Words after “affirmative, but” are added to
  the message and read back. For anything else the phone says “I have not
  changed it” and reads the whole draft again.
- A second request hears the same agreement. It runs at the same time and
  gets only the audio. It knows nothing of the draft, the question, the call or
  what an agent wrote, so none of those can suggest an answer to it.

A call can last up to 30 minutes or 600 requests. A message to an
existing session may contain up to 1,600 characters. Above 400 characters,
the phone reads it in parts. Every part must match and finish playing
before you can approve the whole message. The phone sends it once.
New sessions still take up to 400 characters for their first task.
During readback, say “wait” to pause and “continue” to resume. A yes
while paused resumes the readback and cannot authorize a send.

A new request, hangup, lock or 90 idle seconds discards the draft. Longer
messages get additional time to play. Looking
something up or asking a question keeps the wording and requires another
readback. The usual session identity, activity, lock and duplicate checks run
after that.

If the host is too busy to take a confirmed message, the phone can try again
after two seconds and once more after another four. The broker must explicitly
refuse the send for resource pressure and confirm it has no record of the
operation. The call and relay connection must still be live, the agreement
current and the delivery plan unchanged, including the recipient, turn and
message. A lost reply never triggers a retry. If the broker still refuses,
the phone explains why when it can and reads back the draft for a new agreement.

You can repeat an instruction whose earlier receipt is known. An uncertain
one is never offered again. This question catches mishearing. It is not an
approval and does not change what the agent may do. Mishearing remains
possible, so check the receipt. To go back, set `direct` between calls.

#### Speakerphones

A speakerphone returns the phone's own voice. While it speaks and for one
second after, the `natural` profile passes on only sound clearly louder than
that echo, so the phone does not interrupt itself. You can still talk over
it. With a very loud speaker, wait for the end of the sentence.

#### The last call

A new call goes on where the last one ended. After the greeting it says what the
sessions you were waiting for have written since, one sentence each, and whether
your last message was not sent because the call ended first. It then follows
those sessions again. It says nothing if nothing is new. Nothing is selected and
no message waits for your “affirmative”: to send the earlier one, ask for it, and
the phone reads it to you again.
If you say goodbye after a refusal, the phone remembers the unexpired wording
as unsent. Cancel the draft first to discard it. No agreement carries over.

For this the controller keeps one file, `/state/calls/last.json`, next to the
call journal and with the same rules. It holds the last sixteen lines of the
talk, the last five messages you sent, one that was not sent, and a digest of
the last message of up to five sessions. It holds no message of an agent, but
the phone's own answers can retell one. Each line and message is dropped after
seven days, also when later calls keep the file. A message is noted as possibly
sent before it leaves, so the phone never calls it unsent after a crash. If the
file is missing or damaged, the call starts without it.

#### Call journal

The controller writes one line per request to `/state/calls/YYYY-MM-DD.jsonl`.
It holds the time, the chosen function with the words it heard, the second
listen, whether the readback finished, the phone's answer and how long that
took. It holds session names and drafts, so treat it as private. It holds no
audio. For an agent's reply that was read out it holds only the length. It does
hold answers in the phone's own words, and those can retell what an agent
wrote. When the phone did not understand, it holds the words the phone heard.
When the relay refuses a send, `refusals` lists the reason codes in order,
including any before a successful retry. An unavailable code is `UNSPECIFIED`.
The last line of a call says how well the caller's sound arrived: `lost` is the
seconds of sound that never came, `gap` the longest wait for the next packet in
milliseconds. Both are near 0 and 20 on a good line.
The PBX logs the other direction after each call: the codec, the packets sent,
and how many of them the handset reported as lost.
Files are readable by the controller only and are deleted after seven days. A write failure never
affects a call. To read today's calls:

```bash
kubectl -n teleagent exec deploy/controller -- sh -c 'cat /state/calls/*.jsonl'
```

#### Recovery and release scope

The controller keeps one saved revision and one rollback in a private
atomic file on the state volume. The staged proposal has a separate file.
Neither belongs to the phone ledger or its backups. After loss of the
state volume, stage a reviewed export and preview it again. A corrupt
settings file falls back to default presentation and blocks overwrite.
If a save is unconfirmed, check settings on a fresh call before retrying.

Changes outside the three fields require application review and a new
verified image. Validate the portable tests, paired synthetic calls,
image identities, compatibility and rollback before an idle cutover.
Keep one controller per ledger. Never overwrite running code, replace a
live ledger with an older snapshot, or treat a profile as permission to
deploy. Identity, dispatch, locks and signing remain independently gated.
