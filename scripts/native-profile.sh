#!/bin/sh
# Native profiling for any process, not just Aura targets.
#
#   aura-perf profile --pid PID [--seconds N] [--out DIR] [--json]
#   aura-perf profile [--seconds N] [--out DIR] [--json] -- COMMAND [ARGS...]
#
# Probes perf first (scripts/perf-probe.sh, shared with doctor) and
# samples with the strongest mode this machine allows: call-graph
# dwarf -> fp -> g -> none, event cycles -> cpu-clock (aura-perf#42).
# The chosen mode, degradation and reason are in profile.json; nothing
# is pretended. No Aura binary, no workspace, no LLM.
#
# Exit codes: 0 ok; 1 workload failed but data captured; 2 usage;
# 3 perf unavailable/permission (fix command included).
set -eu

here=$(dirname "$0")
seconds=10
pid=""
out="out"
json=0
while [ $# -gt 0 ]; do
  case "$1" in
    --pid) pid=${2:-}; shift 2 ;;
    --seconds|-s) seconds=${2:-}; shift 2 ;;
    --out) out=${2:-}; shift 2 ;;
    --json) json=1; shift ;;
    --text) json=0; shift ;;
    --) shift; break ;;
    -h|--help)
      sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'
      exit 0 ;;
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
say "profile-mode=$mode event=$event degraded=$degraded"

data="$out/perf.data"
report="$out/profile.txt"
rm -f "$data"
workload_exit=""
wall_ms=""

# ── collect with the probed mode ────────────────────────────────────
# shellcheck disable=SC2086
if [ -n "$pid" ]; then
  [ -r "/proc/$pid" ] || die 2 usage "no such pid: $pid"
  command_line=$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)
  if ! "$perf" record -F 999 $cgflags -e "$event" -p "$pid" -o "$data" -- sleep "$seconds" >"$out/perf-record.log" 2>&1; then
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
  timeout "$seconds" "$perf" record -F 999 $cgflags -e "$event" -o "$data" -- "$@" >"$out/perf-record.log" 2>&1 || rc=$?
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
  "$perf" report --stdio -i "$data" -g none --no-children --sort symbol --percent-limit 0.5 2>/dev/null |
    awk 'BEGIN{print "# overhead  symbol"} /^[[:space:]]*[0-9.]+%/ {print}' |
    head -30
  printf '\nDSO summary:\n'
  "$perf" report --stdio -i "$data" -g none --no-children --sort dso --percent-limit 0.5 2>/dev/null |
    awk 'BEGIN{print "# overhead  dso"} /^[[:space:]]*[0-9.]+%/ {print}' |
    head -20
  if [ -s "$counters" ]; then
    printf '\nCounters:\n'
    cat "$counters"
  fi
} > "$report"

# ── symbolize: dso/symbol/addr/file:line/inline (aura-perf#48) ───────
exe=""
if [ -z "$pid" ] && [ $# -gt 0 ]; then
  case "$1" in
    /*) if [ -x "$1" ]; then exe=$1; fi ;;
    *) p=$(command -v "$1" 2>/dev/null || true)
       if [ -n "$p" ] && [ -x "$p" ]; then exe=$p; fi ;;
  esac
fi
symjson="$out/symbols.json"
python3 "$here/symbolize.py" "$perf" "$data" "$symjson" ${exe:+--exe "$exe"} >/dev/null 2>&1 || \
  printf '{"rows":[],"unknowns":["symbolize-failed"],"plt_calls":[]}\n' > "$symjson"

# ── one machine-readable envelope (aura-perf#46) ────────────────────
python3 - "$out/profile.json" "$report" "$data" "${pid:-}" "$seconds" "$command_line" \
    "$workload_exit" "$out/probe.json" "$symjson" "$here" "$wall_ms" \
    "$event" "$degraded" "$reason" <<'PY'
import json, sys
from pathlib import Path
dest, report, data, pid, seconds, cmd, wexit, probef, symf, here, wall = sys.argv[1:12]
event, degraded, reason = sys.argv[12:15]
sys.path.insert(0, here)
from aura_perf_json import envelope
probe = json.loads(Path(probef).read_text())
sym = json.loads(Path(symf).read_text())
top = sym.get("rows") or []
if not top:  # symbolizer gave nothing: keep the plain symbol table
    import re
    for line in open(report, encoding="utf-8", errors="replace"):
        m = re.match(r"\s*([0-9.]+)%\s+(?:\[[^\]]+\]\s+)?(.*?)\s{2,}.*$", line)
        if m:
            top.append({"overhead_pct": float(m.group(1)), "symbol": m.group(2).strip()})
            if len(top) >= 20:
                break
ok = wexit == ""
doc = envelope("native-profile", ok=ok,
               exit_reason="ok" if ok else "workload-exit",
               artifacts={"report": report, "data": data, "probe": probef,
                          "symbols": symf},
               pid=pid or None, seconds=int(seconds), command=cmd,
               workload_exit=int(wexit) if wexit else None,
               wall_ms=int(wall) if wall else None,
               environment={"perf": probe.get("perf"), "profile_mode": probe.get("mode"),
                            "event": event or probe.get("event"),
                            "requested_event": probe.get("requested_event"),
                            "callgraph": probe.get("callgraph"),
                            "degraded": degraded == "true",
                            "degrade_reason": reason or None,
                            "paranoid": probe.get("paranoid")},
               top=top[:60], unknowns=sym.get("unknowns", []),
               plt_calls=sym.get("plt_calls", []))
Path(dest).write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
PY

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
