#!/usr/bin/env python3
"""aura-perf#53: the CCT diff and query CLIs.

Fixtures are built in a temp dir: a profile-shaped document (native
profile "top" rows) and an evidence-shaped document (a perf CCT). No
perf, no permissions, no Aura binary: the CLIs only read JSON.

  python3 scripts/cct_diff.py diff A.json B.json [--json]
  python3 scripts/cct_diff.py query FILE.json --hot N|--subtree NODE
                                   |--callers SYM|--class C [--json]
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "cct_diff.py"


def profile_doc():
    """A native-profile document: hot rows with callers and sources."""
    return {
        "schema_version": 1,
        "kind": "native-profile",
        "ok": True,
        "exit_reason": "ok",
        "environment": {"perf": "/usr/bin/perf", "profile_mode": "dwarf",
                        "event": "cycles", "callgraph": "dwarf",
                        "degraded": False, "degrade_reason": None,
                        "paranoid": 1},
        "top": [
            {"overhead_pct": 55.5, "dso": "./app", "symbol": "scan_line",
             "symbol_short": "scan_line", "addr": "0x401100",
             "file": "app.c", "line": 42, "inlined_into": [],
             "callers": ["main", "run"], "source": "app.c"},
            {"overhead_pct": 30.0, "dso": "./app", "symbol": "compare_rows",
             "symbol_short": "compare_rows", "addr": "0x401200",
             "file": "app.c", "line": 77, "inlined_into": [],
             "callers": ["scan_line"], "source": "app.c"},
            {"overhead_pct": 14.5, "dso": "./app", "symbol": "main",
             "symbol_short": "main", "addr": "0x401000",
             "file": "app.c", "line": 10, "inlined_into": [],
             "callers": [], "source": "app.c"},
        ],
        "unknowns": [],
    }


def profile_doc_after():
    """The same program, faster in one place and gone in another."""
    doc = profile_doc()
    doc["top"][0]["overhead_pct"] = 40.0
    doc["top"][1]["overhead_pct"] = 25.0
    doc["top"].append({"overhead_pct": 20.0, "dso": "./app",
                       "symbol": "hash_row", "symbol_short": "hash_row",
                       "addr": "0x401300", "file": "app.c", "line": 91,
                       "inlined_into": [], "callers": ["scan_line"],
                       "source": "app.c"})
    doc["top"] = [r for r in doc["top"] if r["symbol"] != "main"]
    return doc


def evidence_doc():
    """An autotune-evidence document: a perf CCT plus its class."""
    return {
        "schema_version": 1,
        "kind": "autotune-evidence",
        "ok": True,
        "exit_reason": "ok",
        "class": "linear-scan",
        "hot-node": "leaf_work",
        "prefix": ["bench-kernel", "worker", "leaf_work"],
        "candidates": [],
        "cct": {
            "kind": "perf-cct",
            "nodes": [
                # Not in cost order: a CCT is a tree, not a ranking.
                {"id": "leaf_work", "define": "leaf_work", "parent": "worker",
                 "stack": ["bench-kernel", "worker", "leaf_work"],
                 "task-clock": 10, "exclusive-ms": 10, "inclusive-ms": 10,
                 "calls": 9},
                {"id": "worker", "define": "worker", "parent": "bench-kernel",
                 "stack": ["bench-kernel", "worker"], "task-clock": 25,
                 "exclusive-ms": 25, "inclusive-ms": 25, "calls": 3},
                {"id": "bench-kernel", "define": "bench-kernel", "parent": "",
                 "stack": ["bench-kernel"], "task-clock": 40,
                 "exclusive-ms": 40, "inclusive-ms": 40, "calls": 1},
            ],
        },
    }


def diagnosis_doc():
    """A diagnosis document: a bottleneck plus the evidence rows."""
    return {
        "schema_version": 1,
        "kind": "diagnosis",
        "ok": True,
        "exit_reason": "ok",
        "bottleneck": {"symbol": "scan_line", "file": "app.c", "line": 42,
                       "share_pct": 55.5, "class": "linear-scan",
                       "class_evidence": "strcmp inside the scan loop"},
        "evidence": {"top": [
            {"overhead_pct": 55.5, "symbol": "scan_line", "file": "app.c",
             "line": 42, "callers": ["main"]},
            {"overhead_pct": 30.0, "symbol": "compare_rows", "file": "app.c",
             "line": 77, "callers": ["scan_line"]},
        ], "degraded": False},
        "hypotheses": [],
    }


def run(args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=ROOT,
                          capture_output=True, text=True, timeout=60)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="aura-perf-cct-diff-"))
    fail = 0

    def check(name, ok, detail=""):
        nonlocal fail
        if ok:
            print("ok cct-diff:", name)
        else:
            print("FAIL cct-diff:", name)
            if detail:
                print(detail[:1200])
            fail += 1

    a = tmp / "profile-a.json"
    b = tmp / "profile-b.json"
    ev = tmp / "evidence.json"
    a.write_text(json.dumps(profile_doc()))
    b.write_text(json.dumps(profile_doc_after()))
    ev.write_text(json.dumps(evidence_doc()))

    # ── diff: one envelope, the node deltas, both hot nodes ──────────
    r = run(["diff", str(a), str(b), "--json"])
    check("diff exits 0", r.returncode == 0, r.stdout + r.stderr)
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    check("diff prints one JSON object", isinstance(doc, dict) and doc.get("kind") == "cct-diff"
          and doc.get("schema_version") == 1 and doc.get("ok") is True
          and doc.get("exit_reason") == "ok", r.stdout[:800])
    rows = {row["id"]: row for row in doc.get("nodes", [])}
    check("diff removes the node that is gone",
          rows.get("main", {}).get("removed") is True
          and rows.get("main", {}).get("before") == 14.5, json.dumps(doc.get("nodes"))[:800])
    check("diff adds the node that appeared",
          rows.get("hash_row", {}).get("added") is True
          and rows.get("hash_row", {}).get("after") == 20.0, json.dumps(doc.get("nodes"))[:800])
    check("diff reports the changed cost",
          rows.get("scan_line", {}).get("before") == 55.5
          and rows.get("scan_line", {}).get("after") == 40.0
          and rows.get("scan_line", {}).get("delta") == -15.5,
          json.dumps(doc.get("nodes"))[:800])
    check("diff names the hot node on both sides",
          doc.get("hot_before") == "scan_line" and doc.get("hot_after") == "scan_line",
          json.dumps(doc)[:800])

    # ── query --hot: the profile's own top order ─────────────────────
    r = run(["query", str(a), "--hot", "3", "--json"])
    check("query --hot exits 0", r.returncode == 0, r.stdout + r.stderr)
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    ids = [n["id"] for n in doc.get("nodes", [])]
    check("query --hot keeps the profile's order",
          doc.get("kind") == "cct-query" and doc.get("ok") is True
          and ids == ["scan_line", "compare_rows", "main"], json.dumps(doc)[:800])

    # ── query --hot on a CCT: the costliest node first ───────────────
    r = run(["query", str(ev), "--hot", "2", "--json"])
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    ids = [n["id"] for n in doc.get("nodes", [])]
    check("query --hot on a cct sorts by cost",
          r.returncode == 0 and ids == ["bench-kernel", "worker"], json.dumps(doc)[:800])

    # ── query --subtree: the node and its descendants ────────────────
    r = run(["query", str(ev), "--subtree", "worker", "--json"])
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    ids = sorted(n["id"] for n in doc.get("nodes", []))
    check("query --subtree returns the descendants",
          r.returncode == 0 and ids == ["leaf_work", "worker"], json.dumps(doc)[:800])

    # ── query --callers: the frames above the node ───────────────────
    r = run(["query", str(a), "--callers", "compare_rows", "--json"])
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    node = (doc.get("nodes") or [{}])[0]
    check("query --callers returns the callers",
          r.returncode == 0 and node.get("id") == "compare_rows"
          and node.get("callers") == ["scan_line"], json.dumps(doc)[:800])

    # ── query --class: every node of that class ──────────────────────
    r = run(["query", str(ev), "--class", "LINEAR-SCAN", "--json"])
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    ids = sorted(n["id"] for n in doc.get("nodes", []))
    check("query --class matches case-insensitively",
          r.returncode == 0 and ids == ["bench-kernel", "leaf_work", "worker"],
          json.dumps(doc)[:800])

    # ── a diagnosis document: the bottleneck carries the class ───────
    diag = tmp / "diagnosis.json"
    diag.write_text(json.dumps(diagnosis_doc()))
    r = run(["query", str(diag), "--class", "linear-scan", "--json"])
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    ids = [n["id"] for n in doc.get("nodes", [])]
    check("a diagnosis document classifies its bottleneck",
          r.returncode == 0 and ids == ["scan_line"], json.dumps(doc)[:800])
    r = run(["diff", str(diag), str(a), "--json"])
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    check("a diff across document kinds still works",
          r.returncode == 0 and doc.get("kind") == "cct-diff"
          and doc.get("hot_before") == "scan_line", json.dumps(doc)[:800])

    # ── a cct against itself: the tree costs are compared ───────────
    r = run(["diff", str(ev), str(ev), "--json"])
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    rows = {row["id"]: row for row in doc.get("nodes", [])}
    check("a cct diff reports the tree costs",
          r.returncode == 0 and rows.get("worker", {}).get("before") == 25
          and rows.get("worker", {}).get("delta") == 0
          and doc.get("hot_after") == "bench-kernel", json.dumps(doc)[:800])

    # ── usage errors are exit 2 ──────────────────────────────────────
    r = run(["query", str(tmp / "nope.json"), "--hot", "3"])
    check("a missing file is exit 2", r.returncode == 2, r.stdout + r.stderr)
    r = run(["query", str(a), "--bogus"])
    check("an unknown flag is exit 2", r.returncode == 2, r.stdout + r.stderr)
    r = run(["query", str(a)])
    check("a missing selector is exit 2", r.returncode == 2, r.stdout + r.stderr)
    r = run(["diff", str(a), str(tmp / "nope.json"), "--json"])
    check("an unparsable document is exit 2 with a usage envelope",
          r.returncode == 2, r.stdout + r.stderr)
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    check("the usage envelope says usage",
          doc.get("ok") is False and doc.get("exit_reason") == "usage", r.stdout[:400])

    shutil.rmtree(tmp, ignore_errors=True)
    return fail


if __name__ == "__main__":
    sys.exit(main())
