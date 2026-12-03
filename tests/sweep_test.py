#!/usr/bin/env python3
"""aura-perf sweep: several diagnoses, and the structural / specific split.

One profile cannot say whether a hot frame is a structural cost (the
program pays it whatever you ask of it) or that one workload's own
cost. Several can: a frame hot in more than one workload is structural.

Hermetic: the documents are written here, no perf and no permission.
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


def doc(symbols, workload_dir):
    """A diagnosis document with the given hypothesis symbols."""
    hyps = []
    for i, (sym, share) in enumerate(symbols):
        hyps.append({"symbol": sym, "share_pct": share,
                     "edit_site": "f.c:%d" % (10 + i), "rank": i + 1})
    return {"schema_version": 1, "kind": "diagnosis", "ok": True,
            "exit_reason": "ok", "aura": {}, "artifacts": {},
            "bottleneck": {"symbol": symbols[0][0] if symbols else None,
                           "class": "network-io-bound",
                           "class_evidence": "", "share_pct": 0.0,
                           "kernel_share_pct": 70.0, "user_share_pct": 10.0},
            "evidence": {"top": [], "callers": [], "degraded": True},
            "hypotheses": hyps, "confidence": "medium", "unknowns": []}


def write_round(root, name, symbols):
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    path = d / "diagnosis.json"
    path.write_text(json.dumps(doc(symbols, name), indent=2))
    return path


def run(args):
    return subprocess.run([str(BIN), "sweep", *args], cwd=ROOT,
                          capture_output=True, text=True, timeout=60)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="aura-perf-sweep-"))
    fail = 0

    def check(name, ok, detail=""):
        nonlocal fail
        if ok:
            print("ok sweep: " + name)
        else:
            print("FAIL sweep: " + name)
            if detail:
                print("   " + detail)
            fail += 1

    # Two workloads share a frame; one frame is in a single workload.
    write_round(tmp, "r0001-get-c4", [("dispatch", 9.0), ("key_eq", 4.0),
                                       ("only_get", 2.0)])
    write_round(tmp, "r0002-set-c4", [("dispatch", 7.0), ("key_eq", 3.0),
                                       ("only_set", 1.0)])
    paths = sorted(str(p) for p in tmp.glob("r*/diagnosis.json"))

    r = run(paths)
    check("sweep runs", r.returncode == 0, r.stdout + r.stderr)
    out = r.stdout
    check("the structural list names the shared frame",
          "dispatch" in out.split("structural hotspots")[1].split("workload-specific")[0]
          if "structural hotspots" in out else False, out)
    check("the workload-specific list names the single-workload frame",
          "only_get" in out.split("workload-specific hotspots")[1]
          if "workload-specific hotspots" in out else False, out)

    r = run(["--json", *paths])
    check("the JSON envelope parses", r.returncode == 0, r.stderr)
    try:
        j = json.loads(r.stdout)
    except Exception as e:
        print("FAIL sweep: the envelope is one JSON object (%s)" % e)
        shutil.rmtree(tmp, ignore_errors=True)
        return 1
    check("the kind is perf-sweep", j.get("kind") == "perf-sweep",
          json.dumps(j.get("kind")))
    check("the workloads are counted", j.get("workloads") == ["get", "set"],
          json.dumps(j.get("workloads")))
    structural = {e["symbol"] for e in j.get("structural") or []}
    specific = {e["symbol"] for e in j.get("workload_specific") or []}
    check("dispatch and key_eq are structural",
          {"dispatch", "key_eq"} <= structural, json.dumps(sorted(structural)))
    check("only_get and only_set are workload-specific",
          {"only_get", "only_set"} <= specific, json.dumps(sorted(specific)))
    check("the structural entries count the workloads",
          all(e.get("workload_count") == 2 for e in j.get("structural") or []),
          json.dumps(j.get("structural")))

    # A file that is not there is a tool failure, not a crash.
    r = run([str(tmp / "nope.json")])
    check("a missing file is exit 3", r.returncode == 3,
          "rc=%s %s" % (r.returncode, r.stderr))

    # A file that is not JSON is a tool failure too.
    bad = tmp / "bad.json"
    bad.write_text("not json")
    r = run([str(bad)])
    check("an unparsable file is exit 3", r.returncode == 3,
          "rc=%s %s" % (r.returncode, r.stderr))

    shutil.rmtree(tmp, ignore_errors=True)
    return fail


if __name__ == "__main__":
    sys.exit(main())
