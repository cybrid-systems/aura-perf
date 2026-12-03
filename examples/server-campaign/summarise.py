#!/usr/bin/env python3
"""Summarise a campaign directory into one report.

Every round of the campaign wrote its own diagnosis JSON. This reads
them all and answers the questions a person (or an agent) has after a
long run:

  - which class each workload lands in
  - which frames are hot across the WHOLE campaign (the structural
    bottlenecks, not one workload's noise)
  - which frame is hot in one workload only (a workload-specific cost)
  - whether anything degraded (the perf tier, the sample count)

  python3 summarise.py <campaign-dir> [--json] [--top N]
"""
import argparse
import collections
import json
import os
import sys


def load_rounds(root):
    rounds = []
    rdir = os.path.join(root, "rounds")
    if not os.path.isdir(rdir):
        rdir = root
    for name in sorted(os.listdir(rdir)):
        path = os.path.join(rdir, name, "diagnosis.json")
        if not os.path.isfile(path):
            continue
        try:
            doc = json.load(open(path))
        except Exception:
            continue
        meta = {}
        mpath = os.path.join(rdir, name, "meta.txt")
        if os.path.isfile(mpath):
            for line in open(mpath):
                if "=" in line:
                    k, _, v = line.partition("=")
                    meta[k.strip()] = v.strip()
        # the round directory carries the workload too (rNNNN-<mode>-cN)
        if "mode" not in meta:
            parts = name.split("-")
            if len(parts) >= 3:
                meta["mode"] = parts[1]
                meta["clients"] = parts[2].lstrip("c")
        rounds.append({"name": name, "doc": doc, "meta": meta})
    return rounds


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--top", type=int, default=12)
    args = ap.parse_args(argv)

    rounds = load_rounds(args.root)
    if not rounds:
        print("no rounds under %s" % args.root, file=sys.stderr)
        return 1

    by_workload = collections.Counter()
    by_class = collections.Counter()
    # symbol -> how many workloads saw it, and its summed share
    frames = collections.defaultdict(lambda: {"workloads": set(), "share": 0.0,
                                             "sites": set()})
    degraded = collections.Counter()
    for r in rounds:
        doc = r["doc"]
        # The workload is the load SHAPE; the client count is a separate
        # axis. A shape seen with 4 and with 8 clients is still one
        # workload, so the key is the mode alone.
        wl = r["meta"].get("mode", "?")
        b = doc.get("bottleneck", {})
        by_workload[wl] += 1
        by_class[b.get("class", "unknown")] += 1
        env = doc.get("environment", {})
        if env.get("degraded"):
            degraded[env.get("degrade_reason") or env.get("event") or "degraded"] += 1
        for h in doc.get("hypotheses") or []:
            sym = h.get("symbol")
            if not sym:
                continue
            f = frames[sym]
            f["workloads"].add(wl)
            f["share"] += float(h.get("share_pct") or 0)
            if h.get("edit_site"):
                f["sites"].add(h["edit_site"])

    structural = sorted(frames.items(),
                        key=lambda kv: (-len(kv[1]["workloads"]), -kv[1]["share"]))
    workload_specific = [(s, f) for s, f in structural if len(f["workloads"]) == 1]

    report = {
        "rounds": len(rounds),
        "by_class": dict(by_class),
        "by_workload": dict(by_workload),
        "degraded": dict(degraded),
        "structural": [
            {"symbol": s, "workloads": len(f["workloads"]),
             "share_pct": round(f["share"], 2),
             "sites": sorted(f["sites"])}
            for s, f in structural[:args.top]
        ],
        "workload_specific": [
            {"symbol": s, "share_pct": round(f["share"], 2),
             "sites": sorted(f["sites"])}
            for s, f in workload_specific[:args.top]
        ],
    }

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0

    print("rounds: %d" % report["rounds"])
    print("classes: " + ", ".join("%s=%d" % kv for kv in sorted(by_class.items())))
    if degraded:
        print("degraded: " + ", ".join("%s=%d" % kv for kv in sorted(degraded.items())))
    print("\nstructural hotspots (hot in the most workloads):")
    for e in report["structural"]:
        print("  %-26s workloads=%-2d share=%6.2f%%  %s"
              % (e["symbol"][:26], e["workloads"], e["share_pct"],
                 ", ".join(e["sites"][:2])))
    if report["workload_specific"]:
        print("\nworkload-specific hotspots:")
        for e in report["workload_specific"]:
            print("  %-26s share=%6.2f%%  %s"
                  % (e["symbol"][:26], e["share_pct"], ", ".join(e["sites"][:2])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
