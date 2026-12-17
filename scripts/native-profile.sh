#!/bin/sh
# Native profiling for any process, not just Aura targets.
#
#   aura-perf profile --pid PID [--seconds N] [--out DIR] [--json]
#                     [--quick] [--no-callgraph] [--rate RATE]
#   aura-perf profile [--seconds N] [--out DIR] [--json]
#                     [--quick] [--no-callgraph] [--rate RATE]
#                     -- COMMAND [ARGS...]
#
# Probes perf first (scripts/perf-probe.sh, shared with doctor) and
# samples with the strongest mode this machine allows: call-graph
# dwarf -> fp -> g -> none, event cycles -> cpu-clock (aura-perf#42).
# The chosen mode, degradation and reason are in profile.json; nothing
# is pretended. No Aura binary, no workspace, no LLM.
#
# The minimal profile.json is written from the fast dso/symbol report
# before the optional srcline and call-graph expansions; those heavy
# passes are bounded, skipped for large data or --quick/#65, and their
# absence is recorded in unknowns. --no-callgraph records no call-graph
# and skips caller expansion; --rate sets perf's sampling frequency.
#
# Exit codes: 0 ok; 1 workload failed but data captured; 2 usage;
# 3 perf unavailable/permission (fix command included).
set -eu

here=$(dirname "$0")
seconds=10
pid=""
out="out"
json=0
quick=0
no_callgraph=0
rate=999
callers_budget=10

usage() {
  cat <<'EOF'
usage: aura-perf profile [options] -- COMMAND [ARGS...]
       aura-perf profile --pid PID [options]
Native profiling for any process, not just Aura targets.

  aura-perf profile --pid PID [--seconds N] [--out DIR] [--json]
                    [--quick] [--no-callgraph] [--rate RATE]
  aura-perf profile [--seconds N] [--out DIR] [--json]
                    [--quick] [--no-callgraph] [--rate RATE]
                    -- COMMAND [ARGS...]

Options:
  --pid PID            attach to this running process
  --seconds N, -s N    sampling window in seconds (default 10)
  --out DIR            output directory (default out)
  --json               print one JSON envelope on stdout
  --text               print the readable summary (default)
  --quick              fast mode: sample and symbol without the heavy
                       srcline / call-graph expansions
  --no-callgraph       record without a call-graph and skip caller expansion
  --callers-budget N   max top symbols to expand callers for on large data (default 10)
  --rate RATE          perf sampling frequency in Hz (default 999)
  -h, --help           show this help

Outputs: profile.txt, profile.json, perf.data, symbols.json, probe.json.
The minimal profile.json is written before the optional slow symbolization
passes, so a timeout never loses the samples (aura-perf#65).
EOF
}

usage_error() {
  echo "aura-perf profile: $1" >&2
  usage >&2
  exit 2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --pid) [ $# -ge 2 ] || usage_error "--pid needs a value"; pid=$2; shift 2 ;;
    --seconds|-s) [ $# -ge 2 ] || usage_error "--seconds needs a value"; seconds=$2; shift 2 ;;
    --out) [ $# -ge 2 ] || usage_error "--out needs a value"; out=$2; shift 2 ;;
    --rate) [ $# -ge 2 ] || usage_error "--rate needs a value"; rate=$2; shift 2 ;;
    --json) json=1; shift ;;
    --text) json=0; shift ;;
    --quick) quick=1; shift ;;
    --no-callgraph) no_callgraph=1; shift ;;
  --callers-budget) [ $# -ge 2 ] || usage_error "--callers-budget needs a value"; callers_budget=$2; shift 2 ;;
    --) shift; break ;;
    -h|--help) usage; exit 0 ;;
    -*) usage_error "unknown flag $1" ;;
    *) break ;;
  esac
done

say() { [ "$json" -eq 1 ] || printf '%s\n' "$1"; }
die() { # die CODE REASON MESSAGE [FIX]
  if [ "$json" -eq 1 ]; then
    python3 -c '
import json, sys
code, reason, msg, fix = int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
doc = {"schema_version": 1, "kind": "native-profile", "ok": False,
       "exit_reason": reason, "error": msg}
if fix: doc["fix"] = fix
print(json.dumps(doc, indent=2))
' "$1" "$2" "$3" "${4:-}"
  else
    echo "aura-perf profile: $3" >&2
    if [ -n "${4:-}" ]; then echo "fix: $4" >&2; fi
  fi
  exit "$1"
}

case "$seconds" in ''|*[!0-9]*) die 2 usage "--seconds must be a positive integer" ;; esac
[ "$seconds" -gt 0 ] || die 2 usage "--seconds must be positive"
case "$rate" in ''|*[!0-9]*) usage_error "--rate must be a positive integer" ;; esac
[ "$rate" -gt 0 ] || usage_error "--rate must be positive"
case "$callers_budget" in ''|*[!0-9]*) usage_error "--callers-budget must be a positive integer" ;; esac
[ "$callers_budget" -gt 0 ] || usage_error "--callers-budget must be positive"

# ── probe: the strongest sampling mode this machine allows ─────────
probe=$(sh "$here/perf-probe.sh" "${PERF_BIN:-}" 2>/dev/null || true)
[ -n "$probe" ] || probe='{"mode":"no-perf","reason":"no-perf"}'
mkdir -p "$out"
printf '%s\n' "$probe" > "$out/probe.json"
perf=$(printf '%s' "$probe" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("perf",""))')
mode=$(printf '%s' "$probe" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("mode",""))')
case "$mode" in
  no-perf) die 3 no-perf "no usable perf on this machine" "aura-perf doctor --install" ;;
  unavailable)
    reason=$(printf '%s' "$probe" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("reason","record-failed"))')
    fix=$(printf '%s' "$probe" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("fix","aura-perf doctor"))')
    die 3 "$reason" "perf record unavailable on this machine ($reason)" "$fix" ;;
esac
event=$(printf '%s' "$probe" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("event","cpu-clock"))')
cgflags=$(printf '%s' "$probe" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("cgflags",""))')
degraded=$(printf '%s' "$probe" | python3 -c 'import json,sys; print(str(json.load(sys.stdin).get("degraded",True)).lower())')
reason=$(printf '%s' "$probe" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("reason",""))')
if [ "$quick" -eq 1 ] || [ "$no_callgraph" -eq 1 ]; then
  if [ "$mode" != "none" ]; then
    mode=none
    degraded=true
    [ -n "$reason" ] || reason=no-callgraph
  fi
  cgflags=""
fi
say "profile-mode=$mode event=$event degraded=$degraded"

data="$out/perf.data"
report="$out/profile.txt"
rm -f "$data" "$out/profile.json" "$out/symbols.json"
workload_exit=""
wall_ms=""
pid_exe=""
pid_cmd0=""
if [ -n "$pid" ]; then
  [ -r "/proc/$pid" ] || die 2 usage "no such pid: $pid"
  command_line=$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)
  pid_cmd0=$(tr '\0' '\n' < "/proc/$pid/cmdline" 2>/dev/null | sed -n '1p' || true)
  if [ -r "/proc/$pid/exe" ]; then
    pid_exe=$(readlink -f "/proc/$pid/exe" 2>/dev/null || true)
  fi
fi

# ── collect with the probed mode ────────────────────────────────────
# shellcheck disable=SC2086
if [ -n "$pid" ]; then
  if ! "$perf" record -F "$rate" $cgflags -e "$event" -p "$pid" -o "$data" -- sleep "$seconds" >"$out/perf-record.log" 2>&1; then
    tail -20 "$out/perf-record.log" >&2 || true
    die 3 record-failed "perf record failed" "aura-perf doctor"
  fi
else
  [ $# -gt 0 ] || die 2 usage "give --pid PID or -- COMMAND"
  command_line="$*"
  # perf record propagates the command's exit code when it ends before
  # the window (aura-perf#35). Data presence is the criterion; the exit
  # rides the report as workload_exit. 124 is timeout's own code.
  rc=0
  t0=$(date +%s%N)
  timeout "$seconds" "$perf" record -F "$rate" $cgflags -e "$event" -o "$data" -- "$@" >"$out/perf-record.log" 2>&1 || rc=$?
  t1=$(date +%s%N)
  wall_ms=$(( (t1 - t0) / 1000000 ))
  if [ "$rc" -ne 0 ] && [ "$rc" -ne 124 ]; then
    workload_exit=$rc
  fi
fi

if [ ! -s "$data" ]; then
  tail -20 "$out/perf-record.log" >&2 || true
  die 3 no-samples "perf produced no samples" "aura-perf doctor"
fi

# ── the event the data really holds (aura-perf#60) ────────────────
# perf accepts an event it cannot sample and samples another one
# instead (no PMU: cycles silently falls back to task-clock). The data
# is the truth: the report names the event that was really recorded,
# never the one that was asked for.
actual=$(sh "$here/perf-event.sh" "$perf" "$data" "$out/perf-record.log")
if [ -n "$actual" ] && [ "$actual" != "$event" ]; then
  say "note: perf recorded $actual, not $event"
  event="$actual"
  degraded=true
  reason="event-fallback"
fi
if [ -n "$workload_exit" ]; then
  say "note: workload exited rc=$workload_exit before the window ended"
fi

# Optional counters. Unsupported PMU events are reported, never invented.
counters="$out/perf-counters.txt"
if [ -n "$pid" ]; then
  "$perf" stat -e task-clock,cycles,instructions,cache-misses,context-switches -p "$pid" -- sleep "$seconds" >"$counters" 2>&1 || true
fi

{
  printf 'native-profile\n'
  printf 'pid: %s\n' "${pid:-launched}"
  printf 'command: %s\n' "$command_line"
  printf 'seconds: %s\n' "$seconds"
  printf 'perf: %s\n' "$perf"
  printf 'profile-mode: %s event=%s degraded=%s\n' "$mode" "$event" "$degraded"
  if [ -n "$reason" ]; then
    printf 'degrade-reason: %s\n' "$reason"
  fi
  if [ -n "$workload_exit" ]; then
    printf 'workload-exit: %s\n' "$workload_exit"
  fi
  printf 'data: %s\n' "$data"
  printf '\nTop self symbols (perf report, no children):\n'
  timeout 8 "$perf" report --stdio -i "$data" -g none --no-children --sort symbol --percent-limit 0.5 2>/dev/null |
    awk 'BEGIN{print "# overhead  symbol"} /^[[:space:]]*[0-9.]+%/ {print}' |
    head -30
  printf '\nDSO summary:\n'
  timeout 8 "$perf" report --stdio -i "$data" -g none --no-children --sort dso --percent-limit 0.5 2>/dev/null |
    awk 'BEGIN{print "# overhead  dso"} /^[[:space:]]*[0-9.]+%/ {print}' |
    head -20
  if [ -s "$counters" ]; then
    printf '\nCounters:\n'
    cat "$counters"
  fi
} > "$report"

# ── target executable for addr2line symbolization (#66) ─────────────
exe=""
if [ -n "$pid" ]; then
  exe=$pid_exe
  if [ -z "$exe" ] && [ -n "$pid_cmd0" ]; then
    case "$pid_cmd0" in
      /*) [ -x "$pid_cmd0" ] && exe=$pid_cmd0 ;;
      *) p=$(command -v "$pid_cmd0" 2>/dev/null || true); [ -n "$p" ] && [ -x "$p" ] && exe=$p ;;
    esac
  fi
elif [ $# -gt 0 ]; then
  case "$1" in
    /*) if [ -x "$1" ]; then exe=$1; fi ;;
    */*) if [ -x "$1" ]; then exe=$(cd "$(dirname "$1")" 2>/dev/null && pwd)/$(basename "$1"); fi ;;
    *) p=$(command -v "$1" 2>/dev/null || true)
       if [ -n "$p" ] && [ -x "$p" ]; then exe=$p; fi ;;
  esac
fi

symjson="$out/symbols.json"

run_symbolize() {
  dest=$1
  shift
  if [ -n "$exe" ]; then
    python3 "$here/symbolize.py" "$perf" "$data" "$dest" --exe "$exe" --callers-budget "$callers_budget" "$@"
  else
    python3 "$here/symbolize.py" "$perf" "$data" "$dest" --callers-budget "$callers_budget" "$@"
  fi
}

# ── one machine-readable envelope (aura-perf#46) ────────────────────
write_profile() {
python3 - "$out/profile.json" "$report" "$data" "${pid:-}" "$seconds" "$command_line" \
    "$workload_exit" "$out/probe.json" "$symjson" "$here" "$wall_ms" \
    "$event" "$degraded" "$reason" "$mode" "$quick" "$rate" "$no_callgraph" <<'PY'
import json, re, sys
from pathlib import Path
dest, report, data, pid, seconds, cmd, wexit, probef, symf, here, wall = sys.argv[1:12]
event, degraded, reason, mode, quick, rate, no_callgraph = sys.argv[12:19]
sys.path.insert(0, here)
from aura_perf_json import envelope
probe = json.loads(Path(probef).read_text())
sym = json.loads(Path(symf).read_text())
top = sym.get("rows") or []
if not top:  # symbolizer gave nothing: keep the plain symbol table
    for line in open(report, encoding="utf-8", errors="replace"):
        if line.startswith("DSO summary"):
            break
        m = re.match(r"\s*([0-9.]+)%\s+(?:\[[^\]]+\]\s+)?(.*?)\s{2,}.*$", line)
        if not m:
            m = re.match(r"\s*([0-9.]+)%\s+(?:\[[^\]]+\]\s+)?(\S+)\s*$", line)
        if m:
            top.append({"overhead_pct": float(m.group(1)), "symbol": m.group(2).strip()})
            if len(top) >= 20:
                break
ok = wexit == ""
skip_reasons = sym.get("skip_reasons") or {}
record_mode = mode or probe.get("mode")
callgraph_recorded = (quick == "0" and no_callgraph == "0"
                      and record_mode not in (None, "", "none"))
next_commands = []
if quick == "1":
    next_commands.append("rerun without --quick to expand bounded callers/srcline")
if no_callgraph == "1":
    next_commands.append("rerun without --no-callgraph to expand callers")
if skip_reasons.get("callers"):
    low = max(10, int(rate) // 5)
    next_commands.append(
        f"aura-perf profile --pid {pid or '<pid>'} --seconds {seconds} --rate {low} "
        f"--callers-budget {sym.get('caller_budget', 10)} --out {Path(dest).parent}-lowrate")
if "no-debuginfo" in (sym.get("unknowns") or []):
    next_commands.append("build the target with debug info (-g / RelWithDebInfo) and rerun profile")
doc = envelope("native-profile", ok=ok,
               exit_reason="ok" if ok else "workload-exit",
               artifacts={"profile": dest, "report": report, "data": data,
                          "probe": probef, "symbols": symf},
               pid=pid or None, seconds=int(seconds), command=cmd,
               workload_exit=int(wexit) if wexit else None,
               wall_ms=int(wall) if wall else None,
               quick=quick == "1", rate=int(rate),
               environment={"perf": probe.get("perf"), "profile_mode": mode or probe.get("mode"),
                            "event": event or probe.get("event"),
                            "requested_event": probe.get("requested_event"),
                            "callgraph": mode if mode else probe.get("callgraph"),
                            "record_mode": record_mode,
                            "callgraph_recorded": callgraph_recorded,
                            "degraded": degraded == "true",
                            "degrade_reason": reason or None,
                            "paranoid": probe.get("paranoid")},
               top=top[:60], unknowns=sym.get("unknowns", []),
               skip_reasons=skip_reasons,
               caller_budget=sym.get("caller_budget"),
               by_thread=sym.get("by_thread", []),
               by_command=sym.get("by_command", []),
               libc_unresolved=sym.get("libc_unresolved", []),
               next_commands=next_commands,
               plt_calls=sym.get("plt_calls", []))
Path(dest).write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
PY
}

# ── phase 1: fast minimal profile.json (aura-perf#65) ───────────────
if ! run_symbolize "$symjson" --quick >/dev/null 2>&1; then
  printf '{"rows":[],"unknowns":["symbolize-failed"],"plt_calls":[]}\n' > "$symjson"
fi
write_profile

# ── phase 2: best-effort srcline/callers, bounded and replaceable ───
if [ "$quick" -eq 0 ]; then
  if [ "$no_callgraph" -eq 1 ]; then
    if run_symbolize "$symjson" --no-callgraph >/dev/null 2>&1; then
      write_profile
    fi
  else
    if run_symbolize "$symjson" >/dev/null 2>&1; then
      write_profile
    fi
  fi
fi

if [ "$json" -eq 1 ]; then
  cat "$out/profile.json"
else
  printf 'native-profile pid=%s seconds=%s mode=%s\n' "${pid:-launched}" "$seconds" "$mode"
  printf 'report: %s\n' "$report"
  printf 'json:   %s\n' "$out/profile.json"
  sed -n '/Top self symbols/,/DSO summary/p' "$report" | sed -n '2,12p'
fi
if [ -n "$workload_exit" ]; then exit 1; fi
exit 0
