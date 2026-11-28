#!/usr/bin/env python3
"""aura-perf#42: the profile degrade chain, level by level, with fake
perf scripts. No PMU, no permissions needed. Also the classified
failure exits (#46): no-perf / paranoid / no-samples are exit 3, a
workload's own non-zero exit is 1 with the report kept (#35)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin" / "aura-perf"


def stub(tmp, name, body):
    p = Path(tmp) / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(0o755)
    return p


# Writes data only when the call-graph flags match `allow`; rejects the
# rest with a paranoid message. `event_ok` gates cycles vs cpu-clock.
def perf_stub(tmp, name, allow, event_ok="cycles", reject="paranoid"):
    msg = ("Access to performance monitoring is limited; perf_event_paranoid setting is 2"
           if reject == "paranoid" else "event not supported")
    return stub(tmp, name, f"""
case "$1" in
  stat) exit 0 ;;
  record)
    cg=none; ev=""
    prev=""
    for a in "$@"; do
      case "$a" in
        -g) cg=g ;;
      esac
      if [ "$prev" = "--call-graph" ]; then cg=$a; fi
      if [ "$prev" = "-e" ]; then ev=$a; fi
      prev=$a
    done
    case "$cg" in
      {allow}) ;;
      *) echo "{msg}" >&2; exit 1 ;;
    esac
    if [ "$ev" = "cycles" ] && [ "{event_ok}" != "cycles" ]; then
      echo "event not supported" >&2; exit 1
    fi
    prev=""; wl=0
    for a in "$@"; do
      if [ "$prev" = "-o" ]; then printf 'data' > "$a"; fi
      if [ "$prev" = "--" ] && [ "$a" != "true" ]; then wl=1; fi
      prev=$a
    done
    if [ "$wl" = "1" ]; then exit ${{WORKLOAD_RC:-0}}; fi
    exit 0 ;;
esac
exit 0
""")


def run(env, args):
    e = dict(os.environ)
    e.update(env)
    return subprocess.run([str(BIN), "profile", *args], cwd=ROOT, env=e,
                          capture_output=True, text=True, timeout=90)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="aura-perf-degrade-"))
    fail = 0

    def check(name, ok, detail=""):
        nonlocal fail
        if ok:
            print("ok degrade:", name)
        else:
            print("FAIL degrade:", name)
            if detail:
                print(detail[:1200])
            fail += 1

    def probe_doc(perf, out):
        r = run({"PERF_BIN": str(perf)},
                ["--seconds", "1", "--out", str(out), "--json", "--", "true"])
        try:
            return r.returncode, json.loads(r.stdout)
        except Exception:
            return r.returncode, {"_raw": r.stdout + r.stderr}

    # Every call-graph level: the probe picks the strongest that works.
    for allow, mode in [("dwarf", "dwarf"), ("fp", "fp"), ("g", "g"), ("none", "none")]:
        perf = perf_stub(tmp, "perf-" + allow, allow)
        rc, doc = probe_doc(perf, tmp / ("out-" + allow))
        env = doc.get("environment", {})
        check(f"level {allow} is chosen", rc == 0 and env.get("profile_mode") == mode
              and env.get("callgraph") == mode, json.dumps(doc)[:600])
        check(f"level {allow} marks degradation", env.get("degraded") is (mode != "dwarf"),
              json.dumps(env))

    # No PMU: cycles rejected everywhere, cpu-clock accepted -> software
    # event, degraded, reason recorded.
    perf = perf_stub(tmp, "perf-nopmu", "none", event_ok="cpu-clock")
    rc, doc = probe_doc(perf, tmp / "out-nopmu")
    env = doc.get("environment", {})
    check("no PMU falls back to cpu-clock", rc == 0 and env.get("event") == "cpu-clock"
          and env.get("degraded") is True, json.dumps(doc)[:600])

    # Everything rejected: classified exit 3 with a fix command.
    perf = perf_stub(tmp, "perf-deny", "never")
    rc, doc = probe_doc(perf, tmp / "out-deny")
    check("all levels denied is exit 3", rc == 3 and doc.get("ok") is False
          and doc.get("exit_reason") == "paranoid" and "fix" in doc,
          json.dumps(doc)[:600])

    # No perf at all: exit 3, no-perf.
    rc, doc = probe_doc(tmp / "nonexistent-perf", tmp / "out-noperf")
    check("no perf is exit 3 no-perf", rc == 3 and doc.get("exit_reason") == "no-perf",
          json.dumps(doc)[:600])

    # Workload exits 3 before the window: report kept, exit 1 (#35).
    perf = perf_stub(tmp, "perf-wl", "dwarf")
    r = run({"PERF_BIN": str(perf), "WORKLOAD_RC": "3"},
            ["--seconds", "2", "--out", str(tmp / "out-wl"), "--json", "--", "false"])
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    check("workload exit keeps data, exit 1", r.returncode == 1
          and doc.get("workload_exit") == 3 and doc.get("ok") is False
          and (tmp / "out-wl" / "profile.txt").is_file(), r.stdout[:600])

    # Usage errors are exit 2.
    r = run({}, ["--seconds", "0", "--json", "--", "true"])
    check("bad seconds is exit 2", r.returncode == 2, r.stdout + r.stderr)

    shutil.rmtree(tmp, ignore_errors=True)
    return fail


if __name__ == "__main__":
    sys.exit(main())
