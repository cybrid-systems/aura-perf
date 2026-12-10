#!/usr/bin/env python3
"""aura-perf spe: SPE report parsing, the no-PMU ask, and the permission gate."""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin" / "aura-perf"
REPORT = """# Samples: 750 of event 'arm_spe_0//'
# Event count (approx.): 750000
# Total Lost Samples: 2
#
# Overhead|     Samples| Weight1|Symbol
# ........|  ............|  ........|......
#
 60.00% | 450        | 100    |[.] hot_load
 40.00% | 300        | 200    |[.] cold_store
"""


def resolve_aura():
    raw = os.environ.get("AURA_BIN", "aura")
    p = Path(raw)
    if p.is_file():
        return p
    found = shutil.which(raw)
    return Path(found) if found else None


def run(env, args):
    e = dict(os.environ)
    e.update(env)
    return subprocess.run([str(BIN), "spe", *args], cwd=ROOT, env=e,
                          capture_output=True, text=True, timeout=90)


def fake(tmp, report, pmu=True, record_ok=True, write_data=True):
    p = Path(tmp) / ("perf-" + str(len(list(Path(tmp).iterdir()))))
    list_line = "  arm_spe_0//  [Kernel PMU event]" if pmu else ""
    body = """#!/bin/sh
case "$1" in
  list)
    echo "%s"
    exit 0 ;;
  record)
    if [ "%s" != "1" ]; then
      echo "perf: Permission denied" >&2
      exit 1
    fi
    out=""
    prev=""
    for a in "$@"; do
      if [ "$prev" = "-o" ]; then out=$a; fi
      prev=$a
    done
    if [ "%s" = "1" ] && [ -n "$out" ]; then printf 'data' > "$out"; fi
    exit 0 ;;
  report)
    cat %s
    exit 0 ;;
esac
exit 0
""" % (list_line, "1" if record_ok else "0", "1" if write_data else "0", report)
    p.write_text(body)
    p.chmod(0o755)
    return p


def main():
    aura = resolve_aura()
    if not aura:
        print("skip spe_cli_test: no aura binary")
        return 0
    tmp = Path(tempfile.mkdtemp(prefix="aura-perf-spe-"))
    fixture = tmp / "report.txt"
    fixture.write_text(REPORT)
    base = {"AURA_BIN": str(aura)}
    fail = 0

    def check(name, ok, detail=""):
        nonlocal fail
        if ok:
            print("ok spe:", name)
        else:
            print("FAIL spe:", name)
            if detail:
                print(detail[:1200])
            fail += 1

    r = run(base, ["--file", str(fixture)])
    check("file mode parses the unique table", "spetrace tool=file" in r.stdout
          and "samples=750" in r.stdout and "avg-weight=140" in r.stdout
          and "spesym [.] hot_load" in r.stdout, r.stdout + r.stderr)
    check("file mode exits 0", r.returncode == 0, f"rc={r.returncode}")

    r = run(dict(base, PERF_BIN="none"), ["--", "true"])
    check("no perf is explicit", "spe unavailable reason=no-perf" in r.stdout,
          r.stdout + r.stderr)
    check("no perf exits 3", r.returncode == 3, f"rc={r.returncode}")

    nopmu = fake(tmp, fixture, pmu=False)
    r = run(dict(base, PERF_BIN=str(nopmu)), ["--", "true"])
    check("no arm_spe PMU is explicit", "spe unavailable reason=no-spe" in r.stdout
          and "arm_spe_pmu" in r.stdout, r.stdout + r.stderr)
    check("no PMU exits 3", r.returncode == 3, f"rc={r.returncode}")

    good = fake(tmp, fixture)
    r = run(dict(base, PERF_BIN=str(good)), ["--", "true"])
    check("live mode parses the report", "spetrace tool=perf" in r.stdout
          and "event=arm_spe_0//" in r.stdout and "avg-weight=140" in r.stdout,
          r.stdout + r.stderr)
    check("live mode exits 0", r.returncode == 0, f"rc={r.returncode}")

    r = run(dict(base, PERF_BIN=str(good)), ["--pid", "123", "--seconds", "1"])
    check("pid mode records a window", "spetrace tool=perf" in r.stdout
          and "event=arm_spe_0//" in r.stdout, r.stdout + r.stderr)
    check("pid mode exits 0", r.returncode == 0, f"rc={r.returncode}")

    denied = fake(tmp, fixture, record_ok=False)
    r = run(dict(base, PERF_BIN=str(denied)), ["--", "true"])
    check("permission is an ask", "spe blocked reason=permission" in r.stdout,
          r.stdout + r.stderr)
    check("permission exits 4", r.returncode == 4, f"rc={r.returncode}")

    empty = fake(tmp, fixture, write_data=False)
    r = run(dict(base, PERF_BIN=str(empty)), ["--", "true"])
    check("empty recording is not a sample", "spe unavailable reason=no-samples" in r.stdout,
          r.stdout + r.stderr)
    check("empty recording exits 3", r.returncode == 3, f"rc={r.returncode}")

    shutil.rmtree(tmp, ignore_errors=True)
    return fail


if __name__ == "__main__":
    sys.exit(main())
