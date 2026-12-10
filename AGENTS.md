# AGENTS.md — aura-perf for agents

One sentence in, evidence out. This file is the whole entry contract;
you should not need to read anything else to install and sample.

## 0. Install (one command)

```sh
curl -fsSL https://raw.githubusercontent.com/cybrid-systems/aura-perf/main/install.sh | sh
```

Works with `/bin/sh=dash`. Installs the pinned Aura nightly and links
`aura-perf` into `~/.local/bin` (add it to PATH). Already checked out?
`./install.sh`. Override the binary with `AURA_BIN`.

## 1. Preflight

```sh
aura-perf doctor --json
```

Read `profile_mode` (what sampling this machine allows) and `fix`
(what to install). `aura-perf doctor --install` installs missing
packages via `sudo -n` (never prompts; prints the post-install state).
No sudo? The degrade chain still samples without call-graphs.

## 2. Decision tree: "why is X slow?"

| X is… | command |
|---|---|
| any native program/batch job | `aura-perf diagnose --seconds 10 -- ./prog args` |
| a running service | `aura-perf diagnose --pid PID --seconds 10` |
| an Aura program, locate only | `aura-perf diagnose -- aura file.aura` |
| an Aura program, optimize it | `aura-perf fix --target file.aura --cmd 'aura file.aura'` |
| an Aura program with a written spec | `aura-perf autotune perf/spec.aura` |
| the built-in demo | `aura-perf autotune` |
| whole-machine CPU/mem/IO/sched | `aura-perf use` then `aura-perf doctor --json` for the missing permission commands |
| load latency on arm64 SPE hardware | `aura-perf spe -- ./prog args` (needs an `arm_spe_0` PMU) |
| compare two runs | `aura-perf diff out-a/profile.json out-b/profile.json` |
| compare many runs, split structural from workload-specific | `aura-perf sweep out/*/diagnosis.json` |
| inspect one profile | `aura-perf query out/profile.json --hot 5` |
| verify a patch you wrote (C etc.) | `aura-perf verify --patch p.diff --build 'gcc -O2 -g slow.c -o slow' --cmd ./slow` |
| run the scenario regression set | `aura-perf eval` |

`diagnose` = sample → symbolize → classify → hypotheses with edit
sites and verify commands. On arm64 with an `arm_spe` PMU, an
`unknown` class gets one SPE load-latency pass; read `evidence.spe`
(it can make the class `memory-latency-bound`). It does not edit your
code. `fix` runs the
closed loop (trials in isolated worldlines, gate, KEEP/ROLLBACK) and
writes `out/spec.generated.aura` you can edit and re-run.

### Reading a server diagnosis

`bottleneck.kernel_share_pct` and `bottleneck.user_share_pct` split
the profile into the part the kernel owns (the syscall and softirq
path) and the part your code owns. On a server the kernel usually owns
most of it, so the bottleneck names the hottest frame **of your code**,
not the top row of the profile.

`hypotheses[]` is ranked (`rank` 1..n): one entry per candidate edit
site in your code, hottest first, each with `edit_site` (`file:line`),
`symbol` and `share_pct`. The `class` gives the change to try; the
sites give where to try it. `class` is `network-io-bound` when the
socket path dominates — the fix there is fewer syscalls per request,
not a faster function.

## 3. Outputs

Everything lands in `out/` **in your current directory** (`--out DIR`
overrides). Machine-readable: add `--json` — stdout is then exactly one
JSON object (`schema_version`, `kind`, `ok`, `exit_reason`, `aura`,
`environment`, `artifacts`). Schema: `docs/schema.md`.

Key files: `out/profile.json` (hotspots with file:line),
`out/diagnosis.json`, `out/report.txt` + `out/summary.json` (autotune
verdict), `out/evidence.json` (full audit), `out/aura.log` (runtime
noise; `AURA_PERF_VERBOSE=1` prints it live).

## 4. Exit codes

| code | meaning |
|---|---|
| 0 | success |
| 1 | workload failed but data was captured (`workload_exit` in JSON) |
| 2 | usage error |
| 3 | tool/permission unavailable — JSON carries `fix` |
| 4 | intend not met (autotune) / tier not full (`doctor --strict`) |

## 5. Common environments

- `perf_event_paranoid=2`, no PMU: normal. The probe degrades
  dwarf→fp→g→none and cycles→cpu-clock; `environment.degraded=true`
  says so. `environment.event` is the event the data really holds:
  perf's silent cycles→task-clock fallback shows up as
  `degraded=true` + `degrade_reason=event-fallback`. No manual
  `PERF_BIN` wrapper needed.
- No perf at all: exit 3, `fix: aura-perf doctor --install`.
- Aura on PATH is not the pinned build: one stderr warning, JSON
  `aura.pinned=false`. `AURA_PERF_STRICT_PIN=1` refuses non-pinned.
- No sudo: nothing prompts; installs are reported as blocked asks.

## 6. Safety boundaries

- Only `doctor --install` touches the system (sudo -n, package
  installs, printed first). Everything else is read-only or writes
  `out/`.
- `fix`/`autotune` trials run in isolated worldlines; your source file
  is never rewritten unless you pass `--apply`.
- `verify` builds and runs your patch in a temporary copy; the
  original directory is untouched.
- LLM proposer is optional (`LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`);
  it only proposes, never keeps. Keys are never written to outputs.

## 7. Ship it (one issue, one commit, one push)

- Develop the issue, verify it, commit on `main`.
- Fast-forward only, no merge commits: `git fetch origin`, rebase the
  local commits onto `origin/main`, then `git push origin HEAD:main`.
- The commit message ends with `Fixes #<issue>`: pushed to `main`,
  GitHub closes the issue. Check afterwards that the issue is closed.
- Credentials: `~/.github-token`, handed to git through a one-shot
  `credential.helper`; never in argv, never in the remote URL.
