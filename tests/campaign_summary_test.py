#!/usr/bin/env python3
"""The campaign summary: one document an agent can act on.

The campaign writes a diagnosis per round. summarise.py reads them all
and answers the question a long run leaves open: where do you start?
The answer is the first STRUCTURAL hotspot -- the frame hot in the most
workloads -- because that is a cost of the program rather than of one
load shape.

It has to be machine-readable: the document carries the standard
aura-perf envelope, so an agent parses it the way it parses every other
aura-perf document.

Hermetic: the round documents are written here, no perf and no server.
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUMMARISE = ROOT / "examples" / "server-campaign" / "summarise.py"

failures = []


def check(name, ok, detail=""):
    print("%s %s%s" % ("ok  " if ok else "FAIL", name,
                       ("  -- " + detail) if detail and not ok else ""))
    if not ok:
        failures.append(name)


def doc(symbols, cls="network-io-bound"):
    hyps = [{"symbol": s, "share_pct": sh, "edit_site": "f.c:%d" % (10 + i),
             "rank": i + 1} for i, (s, sh) in enumerate(symbols)]
    return {"schema_version": 1, "kind": "diagnosis", "ok": True,
            "exit_reason": "ok", "aura": {}, "artifacts": {},
            "bottleneck": {"symbol": symbols[0][0] if symbols else None,
                           "class": cls, "class_evidence": "", "share_pct": 0.0,
                           "kernel_share_pct": 70.0, "user_share_pct": 10.0},
            "evidence": {"top": [], "callers": [], "degraded": True},
            "hypotheses": hyps, "confidence": "medium", "unknowns": []}


def write_round(root, name, mode, symbols):
    d = root / "rounds" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "diagnosis.json").write_text(json.dumps(doc(symbols), indent=2))
    (d / "meta.txt").write_text("round=1 mode=%s clients=4\n" % mode)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="aura-perf-campaign-summary-"))
    try:
        root = tmp / "campaign"
        # 'dispatch' is hot in every workload: structural.
        # 'scan_only' is hot in one: workload-specific. The round
        # directory is named rNNNN-<mode>-cN, like the campaign's own.
        for mode, syms in (("get", [("dispatch", 30.0), ("cmd_eq", 20.0)]),
                           ("set", [("dispatch", 28.0), ("cmd_eq", 18.0)]),
                           ("mixed", [("dispatch", 26.0), ("cmd_eq", 17.0),
                                      ("scan_only", 9.0)]),
                           ("scan", [("dispatch", 25.0), ("cmd_eq", 16.0)])):
            write_round(root, "r0001-%s-c4" % mode, mode, syms)

        p = subprocess.run([sys.executable, str(SUMMARISE), str(root), "--json"],
                           capture_output=True, text=True, timeout=120)
        check("the summary exits 0", p.returncode == 0, p.stderr[:300])
        try:
            j = json.loads(p.stdout)
        except Exception as e:
            check("the summary is one JSON document", False, str(e))
            return 1
        check("the summary is one JSON document", True)

        # The envelope: an agent parses this the way it parses every
        # other aura-perf document.
        check("the kind is campaign-summary", j.get("kind") == "campaign-summary",
              repr(j.get("kind")))
        check("the schema version is 1", j.get("schema_version") == 1,
              repr(j.get("schema_version")))
        check("ok is true", j.get("ok") is True, repr(j.get("ok")))
        check("exit_reason is ok", j.get("exit_reason") == "ok",
              repr(j.get("exit_reason")))
        check("the envelope carries the aura info", "aura" in j, repr(list(j)))

        check("the round count is right", j.get("rounds") == 4, repr(j.get("rounds")))
        check("the classes are counted",
              j.get("by_class", {}).get("network-io-bound") == 4,
              repr(j.get("by_class")))
        check("the workloads are counted",
              j.get("by_workload", {}).get("get") == 1
              and j.get("by_workload", {}).get("scan") == 1,
              repr(j.get("by_workload")))

        # The split: structural (hot in more than one workload) against
        # workload-specific (hot in one).
        struct = {e["symbol"] for e in j.get("structural", [])}
        spec = {e["symbol"] for e in j.get("workload_specific", [])}
        check("a frame hot in every workload is structural", "dispatch" in struct,
              repr(struct))
        check("cmd_eq is structural too", "cmd_eq" in struct, repr(struct))
        check("a frame hot in one workload is workload-specific",
              "scan_only" in spec, repr(spec))

        # The one thing an agent wants: where to start.
        s = j.get("start_here") or {}
        check("start_here names the structural hotspot",
              s.get("symbol") == "dispatch", repr(s.get("symbol")))
        check("start_here gives the edit sites", bool(s.get("sites")),
              repr(s.get("sites")))
        check("start_here says why", "workloads" in (s.get("why") or ""),
              repr(s.get("why")))

        # The text form has to say it too: an agent reading stdout
        # without --json must still find the entry point.
        p2 = subprocess.run([sys.executable, str(SUMMARISE), str(root)],
                            capture_output=True, text=True, timeout=120)
        check("the text summary exits 0", p2.returncode == 0, p2.stderr[:300])
        check("the text summary says where to start",
              "start here:" in p2.stdout and "dispatch" in p2.stdout,
              p2.stdout[-300:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if failures:
        print("\n%d failed: %s" % (len(failures), ", ".join(failures)))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
