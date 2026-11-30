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
#
# A level is also only good for the event it really sampled
# (aura-perf#60): on a host without a PMU, `perf record -e cycles`
# does not fail - perf prints "trying to fall back to task-clock",
# exits 0 and writes the data with the software event. The probe
# reads the event back from the data (`perf evlist -i`) and reports
# THAT event, with degraded=true, instead of the requested one.
set -eu

here=$(dirname "$0")
perf="${1:-${PERF_BIN:-}}"
if [ -z "$perf" ]; then
  perf=$(sh "$here/find-perf.sh" 2>/dev/null || true)
fi
if [ -z "$perf" ] || [ ! -x "$perf" ]; then
  printf '{"perf":"%s","mode":"no-perf","event":"","requested_event":"","callgraph":"","degraded":true,"reason":"no-perf","fix":"aura-perf doctor --install","levels":[]}\n' "${perf:-}"
  exit 0
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT INT TERM

paranoid=$(cat /proc/sys/kernel/perf_event_paranoid 2>/dev/null || echo "")

# try_level EVENT CGFLAGS NAME -> appends a level row; echoes ok/fail
# The event the data really holds is read back from the data file: the
# requested event is not the truth when perf falls back (aura-perf#60).
try_level() {
  ev=$1; cg=$2; name=$3
  rm -f "$tmp/p.data"
  # shellcheck disable=SC2086
  if timeout 10 "$perf" record -F 999 $cg -e "$ev" -o "$tmp/p.data" -- true >"$tmp/p.log" 2>&1 && [ -s "$tmp/p.data" ]; then
    actual=$(sh "$here/perf-event.sh" "$perf" "$tmp/p.data" "$tmp/p.log")
    [ -n "$actual" ] || actual="$ev"
    fb=false
    if [ "$actual" != "$ev" ]; then
      fb=true
      fallback="$actual"
    fi
    level_actual="$actual"
    levels="$levels{\"event\":\"$ev\",\"actual_event\":\"$actual\",\"callgraph\":\"$name\",\"ok\":true,\"fallback\":$fb},"
    return 0
  fi
  err=$(tr '\n' ' ' < "$tmp/p.log" | cut -c1-200)
  cat "$tmp/p.log" >> "$tmp/all.log" 2>/dev/null || true
  levels="$levels{\"event\":\"$ev\",\"callgraph\":\"$name\",\"ok\":false,\"error\":\"$(printf '%s' "$err" | sed 's/\\/\\\\/g; s/"/\\"/g')\"},"
  return 1
}

levels=""
mode=""; cg=""; requested=""; fallback=""; level_actual=""
for ev in cycles cpu-clock; do
  for pair in "dwarf:--call-graph dwarf" "fp:--call-graph fp" "g:-g" "none:"; do
    name=${pair%%:*}; flags=${pair#*:}
    if try_level "$ev" "$flags" "$name"; then
      mode="$name"; requested="$ev"; cg=$flags
      break
    fi
  done
  [ -n "$mode" ] && break
done
# The event the profile will really record: what the data holds.
event="$level_actual"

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
  printf '{"perf":"%s","mode":"unavailable","event":"","requested_event":"","callgraph":"","degraded":true,"reason":"%s","fix":"%s","paranoid":"%s","levels":[%s]}\n' \
    "$perf" "$reason" "$fix" "$paranoid" "${levels%,}"
  exit 0
fi

degraded=false
reason=""
[ "$mode" = "dwarf" ] && [ "$event" = "cycles" ] || degraded=true
if [ -n "$fallback" ]; then
  # perf sampled another event than the one asked for (no PMU): the
  # profile runs a software event, never a PMU cycle count.
  degraded=true
  reason="event-fallback"
fi
printf '{"perf":"%s","mode":"%s","event":"%s","requested_event":"%s","callgraph":"%s","cgflags":"%s","degraded":%s,"reason":"%s","paranoid":"%s","levels":[%s]}\n' \
  "$perf" "$mode" "$event" "$requested" "$mode" "$cg" "$degraded" "$reason" "$paranoid" "${levels%,}"
