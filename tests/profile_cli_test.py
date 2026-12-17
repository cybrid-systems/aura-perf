#!/usr/bin/env python3
"""aura-perf profile launch-mode: a workload that exits non-zero before
the window ends still gets its report (aura-perf#35). perf record
propagates the command's exit code; the samples on disk are the
evidence. A fake perf keeps this hermetic: no PMU, no permissions.
The stub answers the capability probe (record -- true) with success
and writes data, so the degrade chain picks a mode (#42)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin" / "aura-perf"
REPORT = """# Overhead  Symbol
# ........  ....................
#
    62.30%  [.] work
    37.70%  [.] main
"""

REPORT_DSO = """# Overhead  Shared Object  Symbol
# ........  .............  ....................
#
    62.30%  prog           [.] work
    37.70%  prog           [.] main
"""


def slow_perf(tmp):
    """A perf whose srcline/graph reports can be made to sleep."""
    p = Path(tmp) / "perf-slow"
    p.write_text("""#!/bin/sh
out=""
prev=""
for a in "$@"; do
  if [ "$prev" = "-o" ]; then out="$a"; fi
  prev="$a"
done
if [ -n "${PERF_ARGS_LOG:-}" ]; then printf '%s\\n' "$*" >> "$PERF_ARGS_LOG"; fi
case "$1" in
  stat) exit 0 ;;
  record)
    printf 'fake perf data\\n' > "$out"
    exit 0 ;;
  report)
    case "$*" in
      *srcline*)
        case " ${SLOW_STAGES:-} " in *" srcline "*) sleep 30 ;; esac ;;
      *graph*)
        case " ${SLOW_STAGES:-} " in *" graph "*) sleep 30 ;; esac ;;
    esac
    cat <<'EOF'
__REPORT__
EOF
    exit 0 ;;
esac
exit 0
""".replace("__REPORT__", REPORT_DSO))
    p.chmod(0o755)
    return p


def fake_perf(tmp, mode):
    p = Path(tmp) / ("perf-" + mode)
    p.write_text("""#!/bin/sh
out=""
prev=""
wl=0
for a in "$@"; do
  if [ "$prev" = "-o" ]; then out=$a; fi
  if [ "$prev" = "--" ] && [ "$a" != "true" ]; then wl=1; fi
  prev=$a
done
case "$1" in
  stat) exit 0 ;;
  record)
    if [ "%s" = "nodata" ]; then
      echo "perf: Permission denied" >&2
      exit 1
    fi
    printf 'fake perf data\\n' > "$out"
    echo "[ perf record: Captured and wrote 0.025 MB $out (623 samples) ]" >&2
    if [ "$wl" = "1" ]; then exit %s; fi
    exit 0
    ;;
  report)
    cat <<'EOF'
%s
EOF
    exit 0
    ;;
esac
exit 0
""" % (mode, "3" if mode == "workload" else "0", REPORT))
    p.chmod(0o755)
    return p


def run(env, args):
    e = dict(os.environ)
    e.update(env)
    return subprocess.run([str(BIN), "profile", *args], cwd=ROOT, env=e,
                          capture_output=True, text=True, timeout=60)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="aura-perf-profile-"))
    fail = 0

    def check(name, ok, detail=""):
        nonlocal fail
        if ok:
            print("ok profile:", name)
        else:
            print("FAIL profile:", name)
            if detail:
                print(detail[:1200])
            fail += 1

    # The workload exits 3 before the window ends; perf already wrote
    # samples. The report and JSON must exist and carry workload_exit=3.
    out = tmp / "out-workload"
    r = run({"PERF_BIN": str(fake_perf(tmp, "workload"))},
            ["--seconds", "5", "--out", str(out), "--", "false"])
    check("workload exit keeps the report", r.returncode == 1
          and (out / "profile.txt").is_file() and (out / "profile.json").is_file(),
          r.stdout + r.stderr)
    check("exit is a note, not a perf failure",
          "workload exited rc=3" in r.stdout + r.stderr
          and "perf record failed" not in r.stderr,
          r.stdout + r.stderr)
    if (out / "profile.json").is_file():
        doc = json.loads((out / "profile.json").read_text())
        check("json carries workload_exit", doc.get("workload_exit") == 3
              and doc.get("kind") == "native-profile"
              and doc.get("schema_version") == 1, json.dumps(doc))
    if (out / "profile.txt").is_file():
        check("text carries workload-exit",
              "workload-exit: 3" in (out / "profile.txt").read_text(),
              (out / "profile.txt").read_text())

    # A clean exit keeps the old shape: workload_exit null, exit 0.
    out = tmp / "out-clean"
    r = run({"PERF_BIN": str(fake_perf(tmp, "clean"))},
            ["--seconds", "5", "--out", str(out), "--", "true"])
    check("clean exit still reports", r.returncode == 0
          and (out / "profile.json").is_file(), r.stdout + r.stderr)
    if (out / "profile.json").is_file():
        doc = json.loads((out / "profile.json").read_text())
        check("clean exit has no workload_exit", doc.get("workload_exit") is None,
              json.dumps(doc))

    # perf itself failed and produced no data: classified exit 3 (#46).
    out = tmp / "out-nodata"
    r = run({"PERF_BIN": str(fake_perf(tmp, "nodata"))},
            ["--seconds", "5", "--out", str(out), "--", "true"])
    check("no samples is a tool failure", r.returncode == 3
          and not (out / "profile.json").exists(), r.stdout + r.stderr)

    # #65: slow srcline/callgraph reports are bounded and still leave a
    # usable profile.json with actual unknowns, never profile-failed.
    slow = slow_perf(tmp)
    out = tmp / "out-slow"
    env = {"PERF_BIN": str(slow), "SLOW_STAGES": "srcline graph",
           "AURA_PERF_SRCLINE_TIMEOUT": "0.4",
           "AURA_PERF_CALLGRAPH_TIMEOUT": "0.4"}
    t0 = time.time()
    r = run(env, ["--seconds", "1", "--out", str(out), "--json", "--", "true"])
    elapsed = time.time() - t0
    doc = {}
    if (out / "profile.json").is_file():
        doc = json.loads((out / "profile.json").read_text())
    check("slow symbolization still writes profile.json", r.returncode == 0
          and elapsed < 6 and doc.get("top"), "elapsed=%.2s %s" % (elapsed, r.stdout[:400]))
    check("slow heavy reports become unknowns, not no-samples",
          "srcline-timeout" in (doc.get("unknowns") or [])
          and "callers-timeout" in (doc.get("unknowns") or [])
          and "no-samples" not in (doc.get("unknowns") or []),
          json.dumps(doc.get("unknowns")))

    # #65: --quick skips the heavy passes even with a sleeping perf.
    out = tmp / "out-quick"
    env = {"PERF_BIN": str(slow), "SLOW_STAGES": "srcline graph"}
    t0 = time.time()
    r = run(env, ["--seconds", "1", "--out", str(out), "--quick", "--json", "--", "true"])
    elapsed = time.time() - t0
    doc = json.loads((out / "profile.json").read_text()) if (out / "profile.json").is_file() else {}
    check("--quick completes without heavy expansion", r.returncode == 0
          and elapsed < 5 and doc.get("quick") is True,
          "elapsed=%.2s %s" % (elapsed, r.stdout[:400]))
    check("--quick records skipped srcline/callers",
          "srcline-skipped" in (doc.get("unknowns") or [])
          and "callers-skipped" in (doc.get("unknowns") or []),
          json.dumps(doc.get("unknowns")))
    check("--quick records record mode and skip reasons",
          doc.get("environment", {}).get("callgraph_recorded") is False
          and (doc.get("skip_reasons") or {}).get("callers") == "quick"
          and doc.get("next_commands"),
          json.dumps(doc.get("environment")) + " " + json.dumps(doc.get("skip_reasons")))

    # #65: --no-callgraph skips only caller expansion.
    out = tmp / "out-nocg"
    env = {"PERF_BIN": str(slow), "SLOW_STAGES": "graph"}
    t0 = time.time()
    r = run(env, ["--seconds", "1", "--out", str(out), "--no-callgraph",
                  "--json", "--", "true"])
    elapsed = time.time() - t0
    doc = json.loads((out / "profile.json").read_text()) if (out / "profile.json").is_file() else {}
    check("--no-callgraph skips caller expansion", r.returncode == 0
          and elapsed < 5
          and "callers-skipped" in (doc.get("unknowns") or [])
          and "callers-timeout" not in (doc.get("unknowns") or []),
          "elapsed=%.2s %s" % (elapsed, json.dumps(doc.get("unknowns"))))

    # #65: --rate is passed to perf record.
    out = tmp / "out-rate"
    log = tmp / "perf-args.log"
    env = {"PERF_BIN": str(slow), "SLOW_STAGES": "", "PERF_ARGS_LOG": str(log)}
    r = run(env, ["--seconds", "1", "--out", str(out), "--quick",
                  "--rate", "123", "--json", "--", "true"])
    # The probe also logs its own record; the profile's record line has
    # the requested rate and the output path.
    rec = log.read_text() if log.is_file() else ""
    check("--rate reaches perf record", r.returncode == 0
          and any("-F 123" in line and str(out) in line for line in rec.splitlines()),
          rec[-500:] + r.stderr[-300:])

    # #65: the fast phase writes profile.json before the heavy pass, so
    # killing the command mid-symbolization still leaves evidence.
    out = tmp / "out-killed"
    env = dict(os.environ)
    env.update({"PERF_BIN": str(slow), "SLOW_STAGES": "srcline graph"})
    r = subprocess.run(["timeout", "2", str(BIN), "profile", "--seconds", "1",
                        "--out", str(out), "--json", "--", "true"],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=15)
    doc = json.loads((out / "profile.json").read_text()) if (out / "profile.json").is_file() else {}
    check("minimal profile.json exists before heavy expansion finishes",
          (out / "profile.json").is_file() and (out / "profile.txt").is_file()
          and doc.get("top"), "rc=%s files=%s" % (r.returncode, sorted(p.name for p in out.glob('*'))))

    # #67: unknown profile flags print usage and exit 2.
    r = run({}, ["--bogus"])
    check("profile unknown flag is usage error 2",
          r.returncode == 2 and "usage: aura-perf profile" in r.stderr
          and "--quick" in r.stderr, r.stdout + r.stderr)

    shutil.rmtree(tmp, ignore_errors=True)
    return fail


if __name__ == "__main__":
    sys.exit(main())
