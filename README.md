# aura-perf

Evidence-driven performance work for agents and humans.

Two modes:

- **Aura targets** (`autotune`): mine a profile, trial candidates in isolated worldlines, keep or roll back through a deterministic gate.
- **Any native process** (`profile`): `perf`-based hotspots for Redis, PostgreSQL, a game server, a batch binary. No Aura project, no API key.

Runs on a **pinned Aura nightly**. No virtualenv, no config file, no LLM required.

## Install

One command:

```sh
curl -fsSL https://raw.githubusercontent.com/cybrid-systems/aura-perf/main/install.sh | sh
aura-perf
```

The installer clones the repo, installs the Aura nightly pinned in
[`baseline/aura-baseline.json`](baseline/aura-baseline.json), and links
`aura-perf` into `~/.local/bin`.

From a checkout, the same install:

```sh
git clone https://github.com/cybrid-systems/aura-perf.git
cd aura-perf && ./install.sh
```

Use an existing nightly instead of downloading:

```sh
AURA_BIN=/path/to/aura ./install.sh
```

Requirements: `sh`, `curl`, `tar`, `python3`, and `git` for the curl
installer. `perf` is optional and only used by `profile`. Override the
install directory with `AURA_PERF_DIR`, the bin directory with `PREFIX`.

## Quick start

```sh
aura-perf                 # autotune the built-in sum-scan example
aura-perf help            # verbs and environment
aura-perf test            # value tests + round tests
```

No LLM key is needed. If `LLM_API_KEY`, `LLM_BASE_URL` and `LLM_MODEL`
are unset, autotune uses the rule proposer only. Unset is the default and
is fully supported.

## Profile any process

```sh
# attach to a running server
aura-perf profile --pid "$(pgrep -n redis-server)" --seconds 10

# or launch a command under perf for N seconds
aura-perf profile --seconds 10 -- ./my-benchmark --arg
```

Outputs, in the current directory:

- `out/profile.txt` — top self symbols, DSO summary, counters
- `out/profile.json` — the same top rows for agents
- `out/perf.data` — raw `perf` data

A launched command that exits before the window ends — including a
non-zero exit — still gets its report: the samples already captured are
the evidence. The exit code is a note (`workload exited rc=N`), written
to `profile.txt` as `workload-exit:` and to `profile.json` as
`workload_exit` (`null` when the command ran to the window's end).

Example with Redis:

```sh
redis-server --port 6390 --save '' --appendonly no &
aura-perf profile --pid "$(pgrep -n redis-server)" --seconds 10
```

This needs a usable `perf` on the machine. If the PMU does not expose a
counter, it is reported as `<not supported>`; nothing is invented.
`perf record -p` may require `perf_event_paranoid` or root.

**Boundary:** `profile` finds hotspots for any native program. `autotune`
needs an Aura target (a seed with rebindable Aura defines and an oracle);
it does not rewrite C/C++/Redis code. Use `profile` to locate a Redis
bottleneck, then optimize that project in its own language.

## Profile a server for hours

`examples/server-campaign` runs a target under several load shapes for
hours, and tells the structural costs (hot in **every** load) from the
workload-specific ones (hot in one). One profile cannot tell them
apart; several can.

```sh
cd examples/server-campaign
./campaign.sh --server-cmd "./redis-server --port 6399" \
              --port 6399 --out out/campaign --hours 8
python3 summarise.py out/campaign
```

```
structural hotspots (hot in the most workloads):
  dispatch                   workloads=8  share= 13.07%  ar_server.c:1341
  parse_command              workloads=5  share= 11.80%  ar_server.c:6343
  key_eq_hashed              workloads=4  share= 29.55%  ar_core.c:423
workload-specific hotspots:
  ar_core_active_expire      share=  4.69%  ar_core.c:1232
```

The server is restarted each round with a fresh keyspace, so no load
inherits another's state. See [`examples/server-campaign`](examples/server-campaign).

## Autotune an Aura target

The default run uses `examples/sum-scan`:

```sh
aura-perf
cat out/report.txt
```

With an external Aura spec:

```sh
cd my-project
aura-perf autotune perf/spec.aura
```

A spec is a normal Aura file: seed source, timed regions, inputs, oracle,
protected defines, catalog. See
[`docs/capabilities.md`](docs/capabilities.md) and the example in
[`examples/sum-scan/main.aura`](examples/sum-scan/main.aura).

The report's first line is the verdict, e.g.:

```text
verdict intend-met=1 KEEP=3 ROLLBACK=6 speedup-x=81.25 (325ms->4ms n=5 spread=120->0ms)
```

Exit code matches the verdict: `0` when `intend-met=1`, non-zero otherwise.
`aura-perf recheck` re-applies the saved round without re-profiling.

## Optional model proposer

The model only proposes; the checksum, protected set, held-out floor and
budget still decide. Enable it with three variables:

```sh
export LLM_API_KEY=...
export LLM_BASE_URL=https://api.minimax.cn/v1
export LLM_MODEL=MiniMax-M4
aura-perf autotune
```

Leave them unset to run without any network call. Keys are never written
to reports or `out/`.

## Commands

| command | what it does |
|---|---|
| `aura-perf` | `autotune` the built-in example |
| `aura-perf autotune [spec]` | profile, mine, trial, gate |
| `aura-perf recheck [spec]` | re-judge the saved round |
| `aura-perf diagnose -- CMD` | bottleneck + location + class + hypotheses with verify commands |
| `aura-perf fix --target FILE.aura --cmd '…'` | closed loop for an Aura target, no handwritten spec |
| `aura-perf verify --patch p.diff --build '…' --cmd ./prog` | gate your own patch in an isolated copy |
| `aura-perf diff A.json B.json` | compare two profile/diagnosis/evidence documents |
| `aura-perf query FILE.json --hot N` | CCT queries over one document |
| `aura-perf eval` | the one-sentence scenario regression set |
| `aura-perf profile --pid PID` | native `perf` profile for any process |
| `aura-perf sysinfo` | machine inventory |
| `aura-perf check` | 1s CPU/disk/network/interrupt deltas |
| `aura-perf use` | USE: CPU/memory utilization + saturation, scheduler queues, PSI |
| `aura-perf sched --file F` | wakeup latency from a `perf sched latency` trace |
| `aura-perf sched -- CMD` | record and parse a command with `perf sched` (permission) |
| `aura-perf trace --file F` | on/off-CPU from a `sched_switch` trace |
| `aura-perf trace --seconds N` | sample `sched_switch` via tracefs (permission) |
| `aura-perf offcpu --file F` | off-CPU summary from a bpftrace output |
| `aura-perf offcpu --pid PID` | bpftrace off-CPU summary (permission) |
| `aura-perf c2c --file F` | cache-line contention from a `perf c2c` report |
| `aura-perf c2c -- CMD` | record and parse `perf c2c` (permission) |
| `aura-perf mem --file F` | sampled symbols and overhead from `perf mem` |
| `aura-perf mem -- CMD` | record and parse `perf mem` (permission) |
| `aura-perf spe --file F` | Arm SPE load-latency samples from a `perf report` |
| `aura-perf spe --pid PID` | live SPE load latency for a running process (arm64 + SPE) |
| `aura-perf spe -- CMD` | record and parse an Arm SPE session (arm64 + SPE hardware) |
| `aura-perf cachestat --file F` | page-cache hits/misses from bcc `cachestat` |
| `aura-perf cachestat --seconds N` | sample bcc `cachestat` (permission) |
| `aura-perf runqlat --file F` | run-queue latency histogram from bcc `runqlat` |
| `aura-perf biolatency --file F` | block-I/O latency histogram from bcc `biolatency` |
| `aura-perf doctor [--install]` | evidence-source readiness, exact install and permission commands |
| `aura-perf test` | runtime and round tests |
| `aura-perf install` | install nightly if needed, link the command |

## Environment

| variable | default |
|---|---|
| `AURA_BIN` | installed pinned nightly, then `aura` on `PATH` |
| `AURA_PATH` | resolved from the Aura binary |
| `PERF_BIN` | auto-detected usable `perf` |
| `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` | unset; no model call |
| `AURA_PERF_USE_SEC` | 1s window for `use`; 0 takes an instant snapshot |
| `AURA_PERF_TRACEFS` | tracefs root for `trace` (default `/sys/kernel/tracing`) |
| `BPFTRACE_BIN` | bpftrace binary for `offcpu`; auto-detected |
| `CACHESTAT_BIN` | bcc cachestat binary; auto-detected |
| `RUNQLAT_BIN` / `BIOLATENCY_BIN` | bcc histogram binaries; auto-detected |
| `AURA_PERF_SPE_EVENT` | SPE event name; default `arm_spe_0//` from `perf list` (an odd trailing `/` is closed to `//`) |
| `AURA_PERF_SPE_PERIOD` | SPE `-c` sampling interval (default 1000) |
| `AURA_PERF_DOCTOR_GROUPS` | groups `doctor --install` may install (default: non-optional) |
| `AURA_PERF_DIR` | `~/.local/share/aura-perf` for the curl installer |
| `PREFIX` | `~/.local/bin` |
| `AURA_PERF_STRICT_PIN` | unset; `1` refuses an Aura that is not the pinned build |
| `AURA_PERF_VERBOSE` | unset; `1` prints the Aura runtime's own output (it goes to `out/aura.log` otherwise) |
| `AURA_PERF_OUT` | unset; the directory the runtime writes its artifacts to |

More: [`AGENTS.md`](AGENTS.md) (the agent entry contract),
[`docs/schema.md`](docs/schema.md) (the `--json` schema and exit codes),
[`docs/capabilities.md`](docs/capabilities.md),
[`docs/bus.md`](docs/bus.md), [`docs/roadmap.md`](docs/roadmap.md).
