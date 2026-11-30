#!/usr/bin/env python3
"""aura-perf#60: the event a profile really sampled.

On a host without a PMU `perf record -e cycles` does NOT fail: perf
prints "trying to fall back to task-clock", exits 0 and writes the data
with the software event. The probe used to read "record succeeded" as
"cycles is available" and reported event=cycles degraded=false, so an
agent compared a software-event profile against a real cycle count.

The stub perf below reproduces both hosts:
  - FALLBACK=<event>  recording cycles really samples <event> (no PMU)
  - NO_EVLIST=1       this perf has no `evlist` subcommand, so the
                      record log is the only signal of the fallback
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin" / "aura-perf"

STUB = r'''#!/bin/sh
# A perf whose event availability is faked by the environment.
case "$1" in
  stat) exit 0 ;;
  evlist)
    [ -n "$NO_EVLIST" ] && exit 1
    data=""
    prev=""
    for a in "$@"; do
      if [ "$prev" = "-i" ] || [ "$prev" = "--input" ]; then data=$a; fi
      prev=$a
    done
    [ -n "$data" ] && cat "$data"
    exit 0 ;;
  record)
    out=""; ev=""; prev=""
    for a in "$@"; do
      if [ "$prev" = "-o" ]; then out=$a; fi
      if [ "$prev" = "-e" ]; then ev=$a; fi
      prev=$a
    done
    actual="$ev"
    if [ "$ev" = "cycles" ] && [ -n "$FALLBACK" ]; then
      actual="$FALLBACK"
      echo "The cycles event is not supported, trying to fall back to $actual" >&2
    fi
    [ -n "$out" ] && printf '%s' "$actual" > "$out"
    # run the workload after "--"
    while [ $# -gt 0 ]; do
      if [ "$1" = "--" ]; then shift; break; fi
      shift
    done
    if [ $# -gt 0 ]; then exec "$@"; fi
    exit 0 ;;
  report)
    cat <<'EOF'
# Overhead  Shared Object  Symbol                  Source:Line
    62.30%  libc.so.6       [.] strcmp              strcmp+172
    24.80%  slow            [.] strcmp@plt          strcmp@plt+4
EOF
    exit 0 ;;
esac
exit 0
'''


def stub(tmp, name, body):
    p = Path(tmp) / name
    p.write_text(body)
    p.chmod(0o755)
    return p


def perf_stub(tmp, name):
    return stub(tmp, name, STUB)


def run(env, args):
    e = dict(os.environ)
    e.update(env)
    return subprocess.run([str(BIN), "profile", *args], cwd=ROOT, env=e,
                          capture_output=True, text=True, timeout=90)


def probe(perf, env=None):
    e = dict(os.environ)
    e.update(env or {})
    r = subprocess.run(["sh", str(ROOT / "scripts" / "perf-probe.sh"), str(perf)],
                       cwd=ROOT, env=e, capture_output=True, text=True, timeout=90)
    try:
        return json.loads(r.stdout)
    except Exception:
        return {"_raw": r.stdout + r.stderr}


def main():
    tmp = Path(tempfile.mkdtemp(prefix="aura-perf-event-"))
    fail = 0

    def check(name, ok, detail=""):
        nonlocal fail
        if ok:
            print("ok event:", name)
        else:
            print("FAIL event:", name)
            if detail:
                print(detail[:1200])
            fail += 1

    perf = perf_stub(tmp, "perf-nopmu")

    # The probe (doctor's probe too) must not claim cycles on a host
    # that silently samples task-clock.
    doc = probe(perf, {"FALLBACK": "task-clock"})
    check("probe names the sampled event",
          doc.get("event") == "task-clock" and doc.get("requested_event") == "cycles",
          json.dumps(doc))
    check("probe marks the fallback degraded",
          doc.get("degraded") is True and doc.get("reason") == "event-fallback",
          json.dumps(doc))
    levels = doc.get("levels") or []
    check("probe level row carries the real event",
          bool(levels) and levels[0].get("actual_event") == "task-clock"
          and levels[0].get("fallback") is True, json.dumps(doc))

    # The profile reports the same event the data holds.
    out = tmp / "out-nopmu"
    r = run({"PERF_BIN": str(perf), "FALLBACK": "task-clock"},
            ["--seconds", "1", "--out", str(out), "--json", "--", "true"])
    try:
        pdoc = json.loads(r.stdout)
    except Exception:
        pdoc = {}
    env = pdoc.get("environment", {})
    check("profile does not report event=cycles",
          r.returncode == 0 and env.get("event") == "task-clock", r.stdout[:600])
    check("profile marks the fallback degraded",
          env.get("degraded") is True and env.get("degrade_reason") == "event-fallback",
          json.dumps(env))
    report = out / "profile.txt"
    text = report.read_text() if report.is_file() else ""
    check("report names the sampled event", "event=task-clock" in text, text[:400])

    # A host with a real PMU keeps the old behaviour: cycles, not degraded.
    r = run({"PERF_BIN": str(perf)},
            ["--seconds", "1", "--out", str(tmp / "out-pmu"), "--json", "--", "true"])
    try:
        pdoc = json.loads(r.stdout)
    except Exception:
        pdoc = {}
    env = pdoc.get("environment", {})
    check("a real PMU keeps event=cycles",
          r.returncode == 0 and env.get("event") == "cycles"
          and env.get("degraded") is False, json.dumps(env))

    # An old perf without `evlist`: the record log names the fallback.
    r = run({"PERF_BIN": str(perf), "FALLBACK": "task-clock", "NO_EVLIST": "1"},
            ["--seconds", "1", "--out", str(tmp / "out-nolist"), "--json", "--", "true"])
    try:
        pdoc = json.loads(r.stdout)
    except Exception:
        pdoc = {}
    env = pdoc.get("environment", {})
    check("without evlist the record log still names the event",
          r.returncode == 0 and env.get("event") == "task-clock"
          and env.get("degraded") is True, json.dumps(env))

    shutil.rmtree(tmp, ignore_errors=True)
    return fail


if __name__ == "__main__":
    sys.exit(main())
