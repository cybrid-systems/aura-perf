# aura-perf skill

Use when a user asks "why is X slow" or "make X faster" and aura-perf
is available (or installable from
https://github.com/cybrid-systems/aura-perf).

## Steps

1. Install if needed:
   `curl -fsSL https://raw.githubusercontent.com/cybrid-systems/aura-perf/main/install.sh | sh`
2. Preflight: `aura-perf doctor --json` — read `profile_mode`, apply
   `fix` if present (`doctor --install` uses sudo -n, never prompts).
3. Locate: `aura-perf diagnose --seconds 10 -- <command>` (or
   `--pid PID` for a running service). Read `out/diagnosis.json`:
   `bottleneck` (symbol, file:line, class), `hypotheses[]` (edit_site,
   change, constraint, metric, verify).
   For a server, also read `bottleneck.kernel_share_pct` and
   `bottleneck.user_share_pct`: the kernel owns most of a server's
   samples, so the bottleneck is the hottest frame of your code, not
   the top row of the profile. `hypotheses[]` is ranked — several
   candidate sites, hottest first.
4. Aura target, optimize: `aura-perf fix --target file.aura --cmd
   'aura file.aura'` — closed loop until intend met or budget spent;
   exit 0 met, 4 unmet. Review `out/spec.generated.aura`, edit, re-run
   with `aura-perf autotune out/spec.generated.aura`.
5. Non-Aura target: write the patch yourself, then gate it:
   `aura-perf verify --patch p.diff --build '<build cmd>' --cmd <cmd>`
   — KEEP only if output unchanged and faster; original dir untouched.
6. Compare runs: `aura-perf diff a/profile.json b/profile.json`.
   Compare many: `aura-perf sweep out/*/diagnosis.json` — the frames
   hot in more than one workload are structural costs; the ones hot in
   one are that workload's own cost.
7. A server over hours: `examples/server-campaign` runs the target
   under several load shapes and separates the structural costs (hot in
   every load) from the workload-specific ones (hot in one). One
   profile cannot tell them apart; several can. Read the run back with
   `python3 examples/server-campaign/summarise.py <out> --json`: the
   document carries `start_here` (the first structural hotspot and its
   edit sites) — the answer to "where do I start after a long run".

## Reading a server diagnosis

`bottleneck.kernel_share_pct` and `bottleneck.user_share_pct` split the
profile into the part the kernel owns (the syscall and softirq path)
and the part your code owns. On a server the kernel usually owns most
of it, so the bottleneck names the hottest frame **of your code** — not
the top row of the profile, which is a kernel symbol nobody can edit.

`hypotheses[]` is ranked (`rank` 1..n): one entry per candidate edit
site in your code, hottest first, each with `edit_site` (`file:line`),
`symbol` and `share_pct`. The `class` gives the change to try; the
sites give where to try it.

- `network-io-bound` — the socket path dominates: fewer syscalls per
  request, not a faster function.
- `gc/runtime` — the interpreter dominates: the program runs ON an
  Aura runtime, and the runtime's own frames are the cost. Every `aura::`
  frame counts, not just the compiler's: a program whose time is in the
  AST builder or the parser is still the runtime's cost.
- `fiber-handoff` — `futex_wake` dominates: the runtime is handing a
  fiber to another worker, so the cost is the handoff, not a hot
  frame and not a lock you hold.
- `lock-contention` — a lock dominates: shrink the critical section or
  shard it.

## Contract

- Add `--json` for one machine-readable object on stdout
  (`schema_version`, `kind`, `ok`, `exit_reason`, `aura`,
  `environment`, `artifacts`). Schema: docs/schema.md in the repo.
- Exit codes: 0 ok; 1 workload failed with data; 2 usage; 3
  tool/permission (JSON has `fix`); 4 intend unmet.
- Outputs in `out/` of the current directory (`--out DIR`).
- Restricted machines (paranoid=2, no PMU) degrade automatically;
  `environment.degraded=true` is honest, not an error.
- `environment.event` is the event the data really holds (perf's
  silent cycles→task-clock fallback: `degrade_reason=event-fallback`).
- Never write LLM keys into outputs; the model only proposes.
