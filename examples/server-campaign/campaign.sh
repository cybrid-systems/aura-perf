#!/usr/bin/env bash
# A long profiling campaign over a running server, with several loads.
#
#   ./campaign.sh --server-cmd "./redis-server --port 6399" \
#                 --port 6399 --out out/campaign --hours 8
#
# Each round: a fresh server, a fresh keyspace, one workload, one
# aura-perf diagnosis. Every round's JSON is kept, so the rounds can be
# compared afterwards (summarise.py does that).
#
# The point of several workloads: a frame that is hot in EVERY load is
# a structural cost, and a frame that is hot in one load only is that
# workload's own cost. One profile cannot tell them apart.
#
# The Aura-side checks run alongside: the runtime probe every round (it
# names the Aura build whose semantics moved) and the value suite every
# 30th round.
set -uo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
PERF="${PERF:-$HERE/../../bin/aura-perf}"
LOADGEN="$HERE/loadgen.py"
AURA_REPO="${AURA_REPO:-}"
OUT="out/campaign"
HOURS=1
SECS=10
PORT=6399
SERVER_CMD=""
STOP_CMD=""
EXTRA_ENV=""

usage() {
  cat <<'EOF'
campaign.sh - profile a running server under several workloads

  --server-cmd CMD   the command that starts the server (required)
  --stop-cmd CMD     how to stop it (default: pkill on the server cmd's
                     first word)
  --port N           the port the server listens on (default 6399)
  --out DIR          where the rounds land (default out/campaign)
  --hours H          how long to run (default 1)
  --seconds N        the profile window per round (default 10)
  --aura-repo DIR    an Aura repo to run the probe and the value suite
                     against (default: the aura-perf checkout)
  --env "K=V K2=V2"  extra environment for the server

  Environment:
  PERF               the aura-perf command (default: the checkout's)
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --server-cmd) SERVER_CMD="$2"; shift 2 ;;
    --stop-cmd) STOP_CMD="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    --hours) HOURS="$2"; shift 2 ;;
    --seconds) SECS="$2"; shift 2 ;;
    --aura-repo) AURA_REPO="$2"; shift 2 ;;
    --env) EXTRA_ENV="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "campaign.sh: unknown flag $1" >&2; usage >&2; exit 2 ;;
  esac
done

[ -n "$SERVER_CMD" ] || { echo "campaign.sh: --server-cmd is required" >&2; exit 2; }
[ -x "$PERF" ] || PERF=$(command -v aura-perf || true)
[ -n "$PERF" ] || { echo "campaign.sh: no aura-perf found" >&2; exit 3; }
if [ -z "$AURA_REPO" ]; then
  AURA_REPO=$(cd "$HERE/../.." && pwd)
fi

mkdir -p "$OUT/rounds"
LOG="$OUT/campaign.log"
# HOURS may be fractional (0.05 = three minutes), so the deadline is
# computed in seconds.
END=$(awk -v now="$(date +%s)" -v h="$HOURS" 'BEGIN { printf "%d", now + h * 3600 }')

say() { printf '%s %s\n' "$(date -Is)" "$*" | tee -a "$LOG"; }

# The load shapes. The client count is part of the shape: a server with
# 4 clients and one with 12 are different pressures.
WORKLOADS=(
  "get:4"
  "set:4"
  "mixed:4"
  "pipeline:4"
  "bigvalue:4"
  "scan:4"
  "evict:4"
  "ttl:4"
  "get:8"
  "mixed:12"
)

start_server() {
  # Stop whatever is on the port first. The match is on the port, not
  # on the server's path: this script's own command line holds that
  # path, so a path match would take the campaign down with it.
  stop_server
  sleep 0.4
  if [ -n "$EXTRA_ENV" ]; then
    # shellcheck disable=SC2086
    env $EXTRA_ENV $SERVER_CMD >"$OUT/server.log" 2>&1 &
  else
    # shellcheck disable=SC2086
    $SERVER_CMD >"$OUT/server.log" 2>&1 &
  fi
  SERVER_PID=$!
  for _ in $(seq 1 60); do
    if redis-cli -p "$PORT" ping 2>/dev/null | grep -q PONG; then return 0; fi
    sleep 0.2
  done
  return 1
}

stop_server() {
  if [ -n "$STOP_CMD" ]; then
    eval "$STOP_CMD" >/dev/null 2>&1 || true
  elif [ -n "${SERVER_PID:-}" ]; then
    # Only the server's own pid: `kill 0` would signal the whole
    # process group, and the campaign runs in it.
    kill "$SERVER_PID" >/dev/null 2>&1 || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  # Wait for the port to be free. Nothing is killed by pattern here:
  # this script's own command line can carry the port, so a pattern
  # match would take the campaign down with the server.
  for _ in $(seq 1 40); do
    if ! redis-cli -p "$PORT" ping >/dev/null 2>&1; then break; fi
    sleep 0.2
  done
}

round=0
while [ "$(date +%s)" -lt "$END" ]; do
  round=$((round + 1))
  idx=$(( (round - 1) % ${#WORKLOADS[@]} ))
  spec="${WORKLOADS[$idx]}"
  mode="${spec%%:*}"
  clients="${spec##*:}"
  dir="$OUT/rounds/r$(printf '%04d' "$round")-$mode-c$clients"
  mkdir -p "$dir"

  if ! start_server; then
    say "round $round: the server did not come up (see $OUT/server.log)"
    stop_server
    continue
  fi
  pid="${SERVER_PID}"
  echo "$pid" > "$dir/server.pid"

  python3 "$LOADGEN" "$mode" --port "$PORT" --seconds $((SECS + 30)) \
      --clients "$clients" > "$dir/load.log" 2>&1 &
  loadpid=$!
  # Let the load run before the profile window opens: the first moments
  # after a fresh start are the server's own warm-up, not the workload's
  # steady state, and a profile taken there says nothing (it can even
  # catch the server before it has any work to do, which yields no
  # samples at all).
  sleep 8

  "$PERF" diagnose --pid "$pid" --seconds "$SECS" --out "$dir" --json \
      > "$dir/diagnosis.json" 2> "$dir/diagnose.err"
  rc=$?
  wait $loadpid 2>/dev/null

  # The Aura-side check: the probe names the build whose semantics
  # moved, so a nightly that changes the runtime shows up next to the
  # profile that saw it.
  if [ -f "$AURA_REPO/tests/runtime_probe.aura" ]; then
    ( cd "$AURA_REPO" && timeout 60 aura --preset dev tests/runtime_probe.aura \
        > "$dir/aura-probe.log" 2>&1; echo "probe_rc=$?" >> "$dir/aura-probe.log" )
  fi

  {
    echo "round=$round mode=$mode clients=$clients port=$PORT pid=$pid seconds=$SECS diagnose_rc=$rc"
    echo "aura_commit=$(aura --version 2>/dev/null | sed -n 's/.*(\([0-9a-f]*\)).*/\1/p')"
    echo "tool_rev=$(git -C "$AURA_REPO" rev-parse --short HEAD 2>/dev/null)"
    cat "$dir/load.log"
  } > "$dir/meta.txt"

  stop_server

  # The value suite runs with no server up: one of its cases asserts
  # that no live process maps the target's shared object.
  if [ $((round % 30)) -eq 0 ] && [ -d "$AURA_REPO/tests" ]; then
    ( cd "$AURA_REPO" && AURA_SANDBOX=off timeout 300 aura test \
        > "$dir/aura-test.log" 2>&1; echo "test_rc=$?" >> "$dir/aura-test.log" )
  fi

  python3 - "$dir" "$round" "$mode" "$clients" <<'PY' 2>&1 | tee -a "$LOG"
import json, os, sys
d = sys.argv[1]
try:
    doc = json.load(open(os.path.join(d, "diagnosis.json")))
except Exception as e:
    print("round %s (%s c%s): no diagnosis (%s)" % (sys.argv[2], sys.argv[3], sys.argv[4], e))
    raise SystemExit
b = doc.get("bottleneck", {})
env = doc.get("environment", {})
print("round %s %-9s c%-2s class=%-14s sym=%-22s site=%s:%s share=%s%% kernel=%s%% user=%s%%" % (
    sys.argv[2], sys.argv[3], sys.argv[4], b.get("class"),
    (b.get("symbol") or "?")[:22], b.get("file"), b.get("line"),
    b.get("share_pct"), b.get("kernel_share_pct"), b.get("user_share_pct")))
PY
done

say "campaign finished after $round rounds; summarise with: python3 $HERE/summarise.py $OUT"
