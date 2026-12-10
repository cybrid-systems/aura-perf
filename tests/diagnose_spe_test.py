#!/usr/bin/env python3
"""diagnose: SPE load latency is the second opinion when the profile is unknown.

The profile has no rule for `walk_rows`, so the diagnosis runs the SPE
pass. The hottest user frame owns 10% of the SPE samples at 500 weight
against a 59 average: memory-latency-bound, with the same edit site.
A host without the PMU keeps `unknown` and records why.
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

PROFILE = """# Overhead  DSO  Symbol  Source
#
    90.00%  prog  walk_rows  walk.c:10
    10.00%  prog  other_fn  walk.c:20
"""

SPE = """# Samples: 1000 of event 'arm_spe_0//'
# Event count (approx.): 1000000
# Total Lost Samples: 0
#
# Overhead|     Samples| Weight1|Symbol
# ........|  ............|  ........|......
#
 10.00% | 100        | 500    |[.] walk_rows
 90.00% | 900        | 10     |[.] other_fn
"""


def resolve_aura():
    raw = os.environ.get("AURA_BIN", "aura")
    p = Path(raw)
    if p.is_file():
        return p
    found = shutil.which(raw)
    return Path(found) if found else None


def fake(tmp, pmu=True):
    p = Path(tmp) / ("perf-spe-" + ("on" if pmu else "off"))
    p.write_text("""#!/bin/sh
out=""
inp=""
prev=""
for a in "$@"; do
  if [ "$prev" = "-o" ]; then out="$a"; fi
  if [ "$prev" = "-i" ]; then inp="$a"; fi
  prev="$a"
done
case "$1" in
  list)
    %s
    exit 0 ;;
  stat) exit 0 ;;
  record)
    if [ -n "$out" ]; then printf 'fake perf data\\n' > "$out"; fi
    exit 0 ;;
  report)
    case "$inp" in
      *spe.data) cat <<'EOF'
%s
EOF
        ;;
      *) cat <<'EOF'
%s
EOF
        ;;
    esac
    exit 0 ;;
esac
exit 0
""" % ('echo "  arm_spe_0//  [Kernel PMU event]"' if pmu else ":",
       SPE, PROFILE))
    p.chmod(0o755)
    return p


def run(env, out, perf):
    e = dict(os.environ)
    e.update(env)
    e["PERF_BIN"] = str(perf)
    return subprocess.run([str(BIN), "diagnose", "--seconds", "5",
                           "--out", str(out), "--json", "--", "true"],
                          cwd=ROOT, env=e, capture_output=True, text=True,
                          timeout=120)


def main():
    aura = resolve_aura()
    if not aura:
        print("skip diagnose_spe_test: no aura binary")
        return 0
    tmp = Path(tempfile.mkdtemp(prefix="aura-perf-diag-spe-"))
    base = {"AURA_BIN": str(aura), "AURA_PERF_NO_INSTALLED": "1"}
    fail = 0

    def check(name, ok, detail=""):
        nonlocal fail
        if ok:
            print("ok diagnose-spe: " + name)
        else:
            print("FAIL diagnose-spe: " + name)
            if detail:
                print(detail[:1200])
            fail += 1

    out = tmp / "out"
    r = run(base, out, fake(tmp, True))
    check("diagnose completes", r.returncode == 0,
          "rc=%s %s" % (r.returncode, r.stderr[-500:]))
    try:
        doc = json.loads(r.stdout)
    except Exception as e:
        print("FAIL diagnose-spe: envelope is JSON (%s)" % e)
        shutil.rmtree(tmp, ignore_errors=True)
        return 1

    b = doc.get("bottleneck", {})
    ev = (doc.get("evidence") or {}).get("spe") or {}
    hyps = doc.get("hypotheses") or []
    check("SPE changes the class from unknown",
          b.get("class") == "memory-latency-bound", json.dumps(b))
    check("the class evidence names the SPE weight",
          "SPE" in str(b.get("class_evidence", "")) and "weight=500" in str(b.get("class_evidence", "")),
          json.dumps(b))
    check("the edit site is still the hot profile frame",
          b.get("symbol") == "walk_rows" and b.get("file") == "walk.c"
          and b.get("line") == 10, json.dumps(b))
    check("the hypothesis is the load-latency one",
          hyps and hyps[0].get("id") == "cut-load-latency", json.dumps(hyps[:1]))
    check("the SPE evidence is in the envelope",
          ev.get("available") is True and ev.get("samples") == 1000
          and ev.get("avg-weight") == 59, json.dumps(ev))
    check("the SPE artifact is listed",
          (doc.get("artifacts") or {}).get("spe_report") is not None,
          json.dumps(doc.get("artifacts")))

    out2 = tmp / "out-nopmu"
    r = run(base, out2, fake(tmp, False))
    try:
        doc2 = json.loads(r.stdout)
    except Exception:
        doc2 = {}
    ev2 = (doc2.get("evidence") or {}).get("spe") or {}
    check("a host without SPE still diagnoses", r.returncode == 0,
          "rc=%s %s" % (r.returncode, r.stderr[-400:]))
    check("without SPE the class stays unknown",
          (doc2.get("bottleneck") or {}).get("class") == "unknown",
          json.dumps(doc2.get("bottleneck")))
    check("the missing PMU is recorded, not guessed",
          ev2.get("available") is False and ev2.get("reason") == "no-spe",
          json.dumps(ev2))

    shutil.rmtree(tmp, ignore_errors=True)
    return fail


if __name__ == "__main__":
    sys.exit(main())
