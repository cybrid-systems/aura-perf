# aura-perf JSON schema (schema_version 1)

Every `--json` stdout is **one** JSON object. Human text is the default
(`--text`); `--json` replaces it, never mixes with it. aura-perf#46.

## Envelope (every verb)

| field | type | meaning |
|---|---|---|
| `schema_version` | int | always `1` for this document |
| `kind` | string | `native-profile`, `perf-doctor`, `autotune-summary`, `autotune-evidence`, `diagnosis`, `cct-diff`, `cct-query`, `verified-hypothesis`, `eval-report`, `campaign-summary` |
| `ok` | bool | the verb succeeded |
| `exit_reason` | string | `ok`, `workload-exit`, `usage`, `no-perf`, `paranoid`, `no-pmu`, `no-samples`, `record-failed`, `intend-unmet`, `install-failed`, `runtime-error`, … |
| `aura` | object | `{commit, pinned, pin}` — the Aura build used (`null` commit when the verb needs no Aura); `pinned` compares against `baseline/aura-baseline.json` |
| `environment` | object | perf tier: `{perf, profile_mode, event, requested_event, callgraph, degraded, degrade_reason, paranoid}` |
| `artifacts` | object | file paths written (`report`, `data`, `probe`, `symbols`, `summary`, `evidence`, `log`, …) |
| `fix` | string? | on failure: the exact command that changes the situation |

## Exit codes (all verbs)

| code | meaning |
|---|---|
| 0 | success |
| 1 | target/workload failed, but data was captured (`profile`: `workload_exit` set) |
| 2 | usage error |
| 3 | tool/permission unavailable (`fix` included; `doctor --install` is the repair path) |
| 4 | target not met (`autotune` intend unmet; `doctor --strict` tier not full; blocked install) |

## profile (`kind=native-profile`)

`pid`, `seconds`, `command`, `workload_exit` (int|null), `quick`, `rate`,
`top[]` (`overhead_pct`, `dso`, `symbol`, `symbol_short`, `addr`, `offset`,
`file`, `line`, `inlined_into[]`, `callers[]`, `source`, optional
`command`/`pid`/`commands[]` thread attribution; libc rows add `libc_offset`,
`libc_candidate`, `libc_candidate_delta`, `libc_resolution`), `unknowns[]`
(`no-debuginfo`, `libc-unresolved`, `srcline-timeout`, `srcline-skipped`,
`srcline-unavailable`, `callers-timeout`, `callers-partial`, `callers-skipped`,
`callers-unavailable`, `threads-timeout`, `threads-unavailable`,
`profile-timeout`, …), `skip_reasons{}`, `caller_budget`, `by_thread[]`,
`by_command[]`, `libc_unresolved[]`, `next_commands[]`, `plt_calls[]`.

The target executable's symbols are symbolized through its symbol table and
`addr2line`/`llvm-symbolizer` rather than depending on perf's `srcline` sort
(aura-perf#66). Stripped libc rows keep their `dso` and `offset`/`addr` and
are named `libc:unresolved`; when the system libc/exported ranges are
available, `libc_candidate`/`libc_resolution` records exact-range or nearest
export guidance. The minimal `profile.json` is written before the bounded
srcline/call-graph passes; `--quick` and `--no-callgraph` skip them; large
recordings still attempt a bounded partial caller pass for the top
`--callers-budget N` symbols instead of discarding call chains (aura-perf#68).
`environment.record_mode` / `environment.callgraph_recorded` and
`skip_reasons`/`next_commands` state what was recorded or safely skipped;
`by_thread`/`by_command` preserve perf's `comm,pid` attribution (aura-perf#69).

The degrade chain (aura-perf#42): call-graph `dwarf → fp → g → none`,
event `cycles → cpu-clock`. `environment.profile_mode` is the level
actually used; `degraded=true` whenever it is not `dwarf`+`cycles`.
`out/probe.json` holds every level's result (shared with doctor).

`environment.event` is the event the data really holds, not the one
that was asked for (aura-perf#60): on a host without a PMU,
`perf record -e cycles` does not fail — perf falls back to a software
event (`task-clock`) and writes the data anyway. The probe reads the
event back from the data (`perf evlist -i`), so `event` is the sampled
one, `requested_event` is the request, `degraded=true` and
`degrade_reason=event-fallback` say so.

## doctor (`kind=perf-doctor`)

`tier` (`full`/`degraded`), `profile_mode` (what `profile` will do),
`probe` (the shared record probe), `tools[]`, `perms`, `sources[]`,
`sudo`, `installs[]`, `symbolization` (`{srcline, addr2line,
llvm_symbolizer, nm, unresolved_dsos}`). `--install` output is the
**post-install** state.

## autotune (`kind=autotune-summary` / `autotune-evidence`)

summary: `before-ms`, `after-ms`, `before-samples[]`, `after-samples[]`,
`keep`, `rollback`, `hot-child`, `intend-met` (0/1), `speedup-x`,
`verdict-speedup`. evidence adds `class`, `hot-node`, `profile-fp`,
`prefix`, `cct`, `baseline-cct`, `candidates[]`, `memory[]`.

`out/` lands in the caller's directory (`--out DIR` overrides), demo
included. Runtime noise goes to `out/aura.log`; `AURA_PERF_VERBOSE=1`
prints it live.

## diagnose (`kind=diagnosis`)

`bottleneck` `{symbol, file, line, share_pct, class, class_evidence,
kernel_share_pct, user_share_pct}`, `evidence` `{top[], callers[],
degraded}`, `hypotheses[]`
`{id, edit_site, change, constraint, metric, verify, risk, rank, symbol,
share_pct}`, `confidence` (`high|medium|low`), `unknowns[]`.

**The kernel/user split.** `kernel_share_pct` is the share of the samples
that ran in the kernel image; `user_share_pct` is the share that ran in
the target's own code. On a server the kernel owns most of the time
(the syscall and softirq path), so the top row of the profile is a
kernel symbol nobody can edit. The bottleneck therefore names the
hottest frame **of the target's own code**, and the two shares say how
much of the profile a change to the program can move at all.

**`hypotheses[]` is ranked.** One entry per candidate edit site in the
target's own code, hottest first (`rank` 1..n), each with the site's
`file:line` (`edit_site`), its `symbol` and its `share_pct`. The
`class` gives the change to try; the site gives where to try it.

`class` is `network-io-bound` when the profile is dominated by the
socket path (the kernel owns the time, the fix is fewer syscalls per
request, not a hot function), and `fiber-handoff` when `futex_wake`
dominates (the runtime is handing a fiber to another worker; the cost
is the handoff, not a hot frame and not a lock the program holds).

**SPE second opinion.** When the profile rules match nothing
(`class=unknown`), the target is native, and an `arm_spe` PMU exists,
diagnose records one SPE pass and passes its per-symbol weight to the
classifier. The class becomes `memory-latency-bound` only when the hot
user frame is also a long-latency SPE row (>= 1.25x the report's
average weight and >= 5% of the SPE samples). A class matched by the
profile rules is never overridden. `evidence.spe` is present when the
pass was attempted: `available`, `reason` (e.g. `no-spe`, `no-perf`,
`permission`, `budget`), `event`, `samples`, `avg-weight`, `lost`,
`rows[]` `{symbol, samples, overhead-pct, weight}`, and the achieved
`exit_code`. Its artifacts (`spe_report`, `spe_data`, `spe_log`) join
the diagnosis `artifacts`.

## diff / query (`kind=cct-diff` / `cct-query`)

diff: `nodes[]` `{id, before, after, delta, removed, added}`,
`hot_before`, `hot_after`. query: `nodes[]` in the same shape as the
profile CCT.

## sweep (`kind=perf-sweep`)

`sweep` compares several diagnoses. One profile cannot say whether a
hot frame is a structural cost (the program pays it whatever you ask of
it) or that one workload's own cost; several can.

`workloads[]` the workloads the documents cover, `classes{}` the class
each document landed in, `structural[]` and `workload_specific[]`
`{symbol, workloads, workload_count, share_pct, sites[]}`.

A frame in `structural[]` is hot in more than one workload: it is a
cost of the program itself. A frame in `workload_specific[]` is hot in
one: it is that workload's own cost.

## verify (`kind=verified-hypothesis`)

`decision` (`KEEP`/`ROLLBACK`), `reason`, `baseline` `{output_hash,
wall_ms}`, `candidate` `{output_hash, wall_ms}`, `speedup_x`,
`constraints_ok`. The original directory is never modified.

## eval (`kind=eval-report`)

`scenarios[]` `{name, verdict (pass|partial|fail), seconds, mode}`,
`pass_rate`, `p50_seconds`, `p90_seconds`.

## campaign summary (`kind=campaign-summary`)

The campaign (examples/server-campaign) writes one diagnosis per round.
`summarise.py <campaign-dir> [--json] [--top N]` reads them all back
into one document: `rounds`, `by_class{}`, `by_workload{}`,
`degraded{}`, `structural[]` and `workload_specific[]`
`{symbol, workloads, workload_count, share_pct, sites[]}`.

`structural[]` is hot in more than one workload: a cost of the program
itself. `workload_specific[]` is hot in one: that workload's own cost.

`start_here` `{symbol, sites[], why}` is the first structural hotspot —
the frame hot in the most workloads — and the edit sites to look at
first. It is the answer to "where do I start after a long run".
