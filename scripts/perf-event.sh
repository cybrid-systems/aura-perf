#!/bin/sh
# The event a perf.data really holds (aura-perf#60).
#
#   sh scripts/perf-event.sh PERF_BIN DATA [RECORD_LOG]
#
# `perf record -e cycles` does NOT fail on a host without a PMU: perf
# prints "trying to fall back to task-clock", exits 0 and writes the
# data with the software event. The request is not the truth;
# `perf evlist -i` is. Prints the event name (nothing when perf cannot
# tell), so the caller reports what the data holds.
set -eu

perf="${1:-}"
data="${2:-}"
log="${3:-}"

if [ -z "$perf" ] || [ -z "$data" ] || [ ! -f "$data" ]; then
  exit 0
fi

ev=$(timeout 10 "$perf" evlist -i "$data" 2>/dev/null |
     awk 'NF { print $1; exit }' | tr -d '\r' | cut -d: -f1 || true)
if [ -n "$ev" ]; then
  printf '%s\n' "$ev"
  exit 0
fi

# No evlist (or it failed): the record log names the fallback event.
if [ -n "$log" ] && [ -f "$log" ]; then
  fb=$(grep -io "fall[a-z ]*back to [a-z0-9_.-]*" "$log" 2>/dev/null |
       head -1 | awk '{ print $NF }' || true)
  if [ -n "$fb" ]; then
    printf '%s\n' "$fb"
  fi
fi
exit 0
