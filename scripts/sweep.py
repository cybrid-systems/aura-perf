#!/usr/bin/env python3
"""aura-perf sweep: compare several diagnoses and separate the costs.

One profile says where the time went in that run. It cannot say
whether a hot frame is a structural cost (the program pays it whatever
you ask of it) or that one workload's own cost (an expiry sweep under
TTL pressure, say). Several profiles can.

    aura-perf sweep out/rounds/*/diagnosis.json
    aura-perf sweep --json a.json b.json

Each input is a diagnosis document (`kind=diagnosis`). The frames are
named by their hypothesis symbol, so a frame that is hot in many
documents is a structural cost.

Exit codes: 0 ok; 2 usage; 3 a file could not be read.
"""
import argparse
import collections
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from aura_perf_json import envelope


class UsageError(Exception):
    """Bad invocation: exit 2."""


class Unavailable(Exception):
    """A file could not be read: exit 3."""


def load_document(path):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as e:
        raise Unavailable("cannot read %s: %s" % (path, e))
    try:
        return json.loads(text)
    except Exception as e:
        raise Unavailable("cannot parse %s as JSON: %s" % (path, e))


def doc_workload(doc, path):
    """The workload a document belongs to.

    A campaign names the workload in the file's own directory
    (r0007-ttl-c4) or in a meta.txt beside it. A single document has
    no workload, and then it counts as one.
    """
    base = os.path.basename(os.path.dirname(os.path.abspath(path)))
    parts = base.split("-")
    if len(parts) >= 3 and parts[0].startswith("r"):
        return parts[1]
    return os.path.basename(path)


def frames_of(doc):
    """The hypothesis frames of one document: (symbol, share, edit_site)."""
    out = []
    for h in doc.get("hypotheses") or []:
        sym = h.get("symbol")
        if not sym:
            continue
        out.append((sym, float(h.get("share_pct") or 0.0),
                    h.get("edit_site") or ""))
    return out


def sweep(documents):
    """The structural / workload-specific split over several documents."""
    by_frame = collections.defaultdict(lambda: {"workloads": set(), "share": 0.0,
                                                "sites": set()})
    classes = collections.Counter()
    workloads = set()
    for path, doc in documents:
        wl = doc_workload(doc, path)
        workloads.add(wl)
        b = doc.get("bottleneck") or {}
        classes[b.get("class") or "unknown"] += 1
        for sym, share, site in frames_of(doc):
            f = by_frame[sym]
            f["workloads"].add(wl)
            f["share"] += share
            if site:
                f["sites"].add(site)

    total = len(workloads) or 1
    structural = []
    specific = []
    for sym, f in by_frame.items():
        entry = {"symbol": sym,
                 "workloads": len(f["workloads"]),
                 "workload_count": total,
                 "share_pct": round(f["share"], 2),
                 "sites": sorted(f["sites"])}
        if len(f["workloads"]) > 1:
            structural.append(entry)
        else:
            specific.append(entry)
    structural.sort(key=lambda e: (-e["workloads"], -e["share_pct"]))
    specific.sort(key=lambda e: -e["share_pct"])
    return {"workloads": sorted(workloads),
            "classes": dict(classes),
            "structural": structural,
            "workload_specific": specific}


def parse_args(argv):
    p = argparse.ArgumentParser(prog="aura-perf sweep", add_help=True)
    p.add_argument("files", nargs="+")
    p.add_argument("--json", action="store_true")
    p.add_argument("--top", type=int, default=12)
    return p.parse_args(argv)


def print_sweep(doc):
    print("workloads: %d  (%s)" % (len(doc["workloads"]),
                                    ", ".join(doc["workloads"][:12])))
    print("classes: " + ", ".join("%s=%d" % kv
                                   for kv in sorted(doc["classes"].items())))
    print("\nstructural hotspots (hot in more than one workload):")
    for e in doc["structural"]:
        print("  %-26s workloads=%-2d/%-2d share=%6.2f%%  %s"
              % (e["symbol"][:26], e["workloads"], e["workload_count"],
                 e["share_pct"], ", ".join(e["sites"][:2])))
    if doc["workload_specific"]:
        print("\nworkload-specific hotspots (hot in one workload):")
        for e in doc["workload_specific"]:
            print("  %-26s share=%6.2f%%  %s"
                  % (e["symbol"][:26], e["share_pct"], ", ".join(e["sites"][:2])))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    try:
        args = parse_args([a for a in argv if a != "sweep"])
        documents = [(p, load_document(p)) for p in args.files]
        doc = envelope("perf-sweep", ok=True, exit_reason="ok",
                       artifacts={"documents": [p for p, _ in documents]},
                       **sweep(documents))
        if as_json:
            print(json.dumps(doc, indent=2, ensure_ascii=False))
        else:
            print_sweep(doc)
        return 0
    except UsageError as e:
        print("aura-perf sweep: %s" % e, file=sys.stderr)
        return 2
    except Unavailable as e:
        if as_json:
            print(json.dumps(envelope("perf-sweep", ok=False,
                                      exit_reason="unavailable",
                                      fix="aura-perf doctor --json"),
                             indent=2, ensure_ascii=False))
        else:
            print("aura-perf sweep: %s" % e, file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
