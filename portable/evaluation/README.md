# Speech evaluation for the natural profile

These probes send synthetic speech to the real provider. They never contact a
controller, relay, broker or agent. They cost money, so each one refuses to
run without a meter supplied by the caller.

| File | Purpose |
|---|---|
| `corpus.py` | Caller lines and the outcome each should produce. Append only, so recordings keep their ids. |
| `synth.py` | Speaks lines once. Keep the recordings and reuse them. |
| `route_probe.py` | Replays recordings through the same routing request the phone uses. |
| `speech_probe.py` | Checks that a readback speaks a draft word for word. |
| `call_probe.py` | Runs a whole call through the real voice process, gate and call state with fake sessions. |

Each probe reads its input from variables placed before its source.

- `JOB` is a JSON string. See the loop over `job` in each file for its shape.
- `WORKERS` is the number of connections. The routing probe never uses more
  than two.
- `meter.ask(worst)` reserves the highest price one response could cost and
  raises when the allowance would be passed. `meter.settle(held, usage)`
  replaces it with the reported price. `meter.report()` prints the total.
- `call_probe.py` also needs `SOURCES`, a map of module name to source text,
  and `FIXTURE`, the `Synthetic` class from `../test_sessions.py`.

Keep a durable total outside the probe. Reserve the allowance before starting
and charge all of it if the probe never reports.

The groups `f` and `p` were used to write the prompt. Judge the prompt on `h`
and `q`, which were not. Once a held-out line changes the prompt it is no
longer held out, so add new ones.
