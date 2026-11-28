#!/bin/sh
# Shared perf capability probe (aura-perf#42/#43). doctor and profile
# run the SAME probe, so doctor's profile-mode is what profile will do.
#
#   sh scripts/perf-probe.sh [PERF_BIN]
#
# Prints one JSON object on stdout: the strongest sampling mode this
# machine allows, every level's result, and a classified failure reason
# with the fix command when nothing works.
#
# Levels, strongest first (call-graph): dwarf, fp, g, none.
# Events, strongest first: cycles (PMU), cpu-clock (software).
# A level is usable when `perf record ... -- true` exits 0 AND wrote
# data: some perf builds exit 0 after silently dropping every sample.
set -eu

perf="${1:-${PERF_BIN:-}}"
if [ -z "$perf" ]; then
  perf=$(sh "$(dirname "$0")/find-perf.sh" 2>/dev/null || true)
fi
if [ -z "$perf" ] || [ ! -x "$perf" ]; then
  printf '{"perf":"%s","mode":"no-perf","event":"","callgraph":"","degraded":true,"reason":"no-perf","fix":"aura-perf doctor --install","levels":[]}\n' "${perf:-}"
  exit 0
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT INT TERM

paranoid=$(cat /proc/sys/kernel/perf_event_paranoid 2>/dev/null || echo "")

# try_level EVENT CGFLAGS NAME -> appends a level row; echoes ok/fail
try_level() {
  ev=$1; cg=$2; name=$3
  rm -f "$tmp/p.data"
  # shellcheck disable=SC2086
  if timeout 10 "$perf" record -F 999 $cg -e "$ev" -o "$tmp/p.data" -- true >"$tmp/p.log" 2>&1 && [ -s "$tmp/p.data" ]; then
    levels="$levels{\"event\":\"$ev\",\"callgraph\":\"$name\",\"ok\":true},"
    return 0
  fi
  err=$(tr '\n' ' ' < "$tmp/p.log" | cut -c1-200)
  cat "$tmp/p.log" >> "$tmp/all.log" 2>/dev/null || true
  levels="$levels{\"event\":\"$ev\",\"callgraph\":\"$name\",\"ok\":false,\"error\":\"$(printf '%s' "$err" | sed 's/\\/\\\\/g; s/"/\\"/g')\"},"
  return 1
}

levels=""
mode=""; event=""; cg=""
for ev in cycles cpu-clock; do
  for pair in "dwarf:--call-graph dwarf" "fp:--call-graph fp" "g:-g" "none:"; do
    name=${pair%%:*}; flags=${pair#*:}
    if try_level "$ev" "$flags" "$name"; then
      mode="$name"; event="$ev"; cg=$flags
      break
    fi
  done
  [ -n "$mode" ] && break
done

if [ -z "$mode" ]; then
  reason="record-failed"
  fix="aura-perf doctor"
  if grep -qi "paranoid\|permission\|not permitted\|access to performance" "$tmp/all.log" 2>/dev/null; then
    reason="paranoid"
    fix="sudo sysctl kernel.perf_event_paranoid=1"
  elif grep -qi "not supported\|no hardware\|invalid event" "$tmp/all.log" 2>/dev/null; then
    reason="no-pmu"
    fix="perf record -e cpu-clock (software event); aura-perf doctor"
  fi
  printf '{"perf":"%s","mode":"unavailable","event":"","callgraph":"","degraded":true,"reason":"%s","fix":"%s","paranoid":"%s","levels":[%s]}\n' \
    "$perf" "$reason" "$fix" "$paranoid" "${levels%,}"
  exit 0
fi

degraded=false
[ "$mode" = "dwarf" ] && [ "$event" = "cycles" ] || degraded=true
printf '{"perf":"%s","mode":"%s","event":"%s","callgraph":"%s","cgflags":"%s","degraded":%s,"reason":"","paranoid":"%s","levels":[%s]}\n' \
  "$perf" "$mode" "$event" "$mode" "$cg" "$degraded" "$paranoid" "${levels%,}"
