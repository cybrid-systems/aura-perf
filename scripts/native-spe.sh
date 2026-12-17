#!/bin/sh
# Arm SPE load latency by symbol as values.
#
#   aura-perf spe --file spe.txt
#   aura-perf spe --pid PID [--seconds N]
#   aura-perf spe -- COMMAND [ARGS...]
#
# SPE is an arm64 hardware unit. The PMU must be registered by the
# kernel (arm_spe_pmu) from firmware, and on a VM the hypervisor must
# pass it through; there is no software install that adds it.
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)
AURA=${AURA_BIN:-aura}
file=""
pid=""
seconds=""
while [ $# -gt 0 ]; do
  case "$1" in
    --file) file=${2:-}; shift 2 ;;
    --pid) pid=${2:-}; shift 2 ;;
    --seconds|-s) seconds=${2:-}; shift 2 ;;
    --) shift; break ;;
    *) break ;;
  esac
done

parse() {
  AURA_PERF_SPE_FILE="$1" AURA_PERF_SPE_TOOL="$2" \
    "$AURA" --preset dev --grant exec "$ROOT/scripts/spe-parse.aura"
}

if [ -n "$file" ]; then
  [ -f "$file" ] || { echo "spe: no such file: $file" >&2; exit 2; }
  parse "$file" file
  exit $?
fi
if [ -z "$pid" ] && [ $# -eq 0 ]; then
  echo "spe: usage: aura-perf spe --file FILE | aura-perf spe --pid PID [--seconds N] | aura-perf spe -- COMMAND [ARGS...]" >&2
  exit 2
fi
if [ -n "$pid" ] && [ $# -gt 0 ]; then
  echo "spe: use --pid PID or -- COMMAND, not both" >&2
  exit 2
fi
if [ -n "$pid" ]; then
  seconds=${seconds:-8}
  case "$seconds" in
    ''|*[!0-9]*) echo "spe: --seconds must be a positive integer" >&2; exit 2 ;;
  esac
  [ "$seconds" -gt 0 ] || { echo "spe: --seconds must be positive" >&2; exit 2; }
fi

perf=${PERF_BIN:-}
if [ -z "$perf" ]; then
  perf=$(command -v perf 2>/dev/null || true)
fi
if [ -z "$perf" ] || [ "$perf" = "none" ] || [ ! -x "$perf" ]; then
  echo "spe unavailable reason=no-perf command=\"aura-perf doctor --install\" fallback=profile"
  exit 3
fi

# The event name comes from perf itself: implementations register the
# PMU as arm_spe_0 and some perf versions also accept the arm_spe alias.
list=$("$perf" list 2>/dev/null || true)
spe_name=$(printf '%s\n' "$list" | sed -n 's/.*\(arm_spe[^ ]*\)\/\/.*/\1/p' | head -1)
if [ -z "$spe_name" ] && [ ! -r /sys/bus/event_source/devices/arm_spe_0/type ]; then
  echo "spe unavailable reason=no-spe arch=$(uname -m) command=\"sudo modprobe arm_spe_pmu\" why=\"no arm_spe PMU: needs SPE hardware and a firmware description; a VM must pass it through\" fallback=profile"
  exit 3
fi
spe_name=${spe_name:-arm_spe_0}

# perf's PMU event syntax is PMU/opts/: the two slashes must pair.
# `perf list` prints "arm_spe_0/" for a PMU without format options, and
# that bare trailing slash is a parser error in `perf record -e`.
# Balance it: no slash -> //, odd count -> add one, even -> keep.
normalise_spe_event() {
  e=$1
  case $e in
    */*)
      n=$(printf '%s' "$e" | tr -cd '/' | wc -c | tr -d ' ')
      if [ $((n % 2)) -ne 0 ]; then
        e="$e/"
      fi
      ;;
    *) e="$e//" ;;
  esac
  printf '%s\n' "$e"
}

event=$(normalise_spe_event "${AURA_PERF_SPE_EVENT:-$spe_name}")
period=${AURA_PERF_SPE_PERIOD:-1000}

outdir=${AURA_PERF_OUT:-out}
mkdir -p "$outdir"
data=$outdir/spe.data
txt=$outdir/spe.txt
log=$outdir/spe.log
rm -f "$data" "$txt"

set +e
if [ -n "$pid" ]; then
  "$perf" record -e "$event" -c "$period" -p "$pid" -o "$data" -- sleep "$seconds" >"$log" 2>&1
else
  "$perf" record -e "$event" -c "$period" -o "$data" -- "$@" >"$log" 2>&1
fi
rc=$?
set -e
if [ "$rc" -ne 0 ]; then
  if grep -Eqi 'permission|not permitted|paranoid|access to performance' "$log"; then
    echo "spe blocked reason=permission command=\"sudo sysctl -w kernel.perf_event_paranoid=2\" fallback=profile"
    exit 4
  fi
  if grep -Eqi 'cannot find pmu|missing kernel support|not supported|arm_spe' "$log"; then
    echo "spe unavailable reason=no-spe command=\"sudo modprobe arm_spe_pmu\" fallback=profile"
    exit 3
  fi
  echo "spe record failed rc=$rc log=$log" >&2
  tail -5 "$log" >&2 || true
  exit 1
fi
if [ ! -s "$data" ]; then
  echo "spe unavailable reason=no-samples command=\"perf record -e $event\" fallback=profile"
  exit 3
fi

# i1i: only the unique "instructions" group, so rows are not counted
# once per group. weight1: perf's average SPE latency per symbol.
set +e
"$perf" report --stdio --itrace=i1i -s symbol \
  -F overhead,sample,weight1 -t '|' -i "$data" >"$txt" 2>"$outdir/spe-report.err"
rc=$?
set -e
if [ "$rc" -ne 0 ]; then
  echo "spe report failed rc=$rc log=$outdir/spe-report.err" >&2
  exit 1
fi
parse "$txt" perf
