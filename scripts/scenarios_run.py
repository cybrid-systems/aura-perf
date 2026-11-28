#!/usr/bin/env python3
"""aura-perf eval (aura-perf#57): the one-sentence scenario set.

Each scenario under tests/scenarios/ has a build script, a one-line
request and expected.json. The judge runs the scenario's verb and
scores it pass/partial/fail; this runs the whole set, reports the
success rate and the timings, and fails when the rate drops below the
floor.

  aura-perf eval [--json] [--only NAME] [--min-pass-rate P]

Exit codes: 0 the set is healthy; 4 the rate or a timing is below the
floor; 2 usage error; 3 a scenario could not run at all.
"""
import argparse
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCEN = ROOT / "tests" / "scenarios"
sys.path.insert(0, str(ROOT / "scripts"))
from aura_perf_json import envelope

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_UNAVAILABLE = 3
EXIT_UNMET = 4


def run(cmd, timeout=600, cwd=None):
    try:
        p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True,
                           text=True, timeout=timeout, cwd=cwd)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def percentile(values, pct):
    if not values:
        return None
    xs = sorted(values)
    k = max(0, min(len(xs) - 1, int(round((pct / 100.0) * (len(xs) - 1)))))
    return xs[k]


def main():
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--only", action="append", default=[])
    ap.add_argument("--min-pass-rate", type=float, default=80.0)
    ap.add_argument("--max-p90", type=float, default=0.0,
                    help="fail when the P90 seconds exceed this (0 = no limit)")
    args = ap.parse_args()

    if not SCEN.is_dir():
        print("eval: no scenario directory", file=sys.stderr)
        return EXIT_UNAVAILABLE
    names = sorted(d.name for d in SCEN.iterdir()
                   if d.is_dir() and (d / "expected.json").exists())
    if args.only:
        wanted = set(args.only)
        names = [n for n in names if n in wanted]
        if not names:
            print(f"eval: no such scenario: {','.join(args.only)}", file=sys.stderr)
            return EXIT_USAGE
    if not names:
        print("eval: the scenario set is empty", file=sys.stderr)
        return EXIT_UNAVAILABLE

    results = []
    for name in names:
        t0 = time.time()
        rc, out, err = run([sys.executable, str(SCEN / "judge.py"), name],
                           timeout=900)
        secs = round(time.time() - t0, 2)
        try:
            doc = json.loads(out)
            first = (doc.get("results") or [{}])[0]
        except Exception:
            first = {"verdict": "fail", "reason": f"judge-rc={rc}"}
        row = {"name": name, "verdict": first.get("verdict", "fail"),
               "seconds": first.get("seconds", secs),
               "mode": first.get("mode"),
               "symbol": first.get("symbol"),
               "class": first.get("class"),
               "reason": first.get("reason", "")}
        if row["verdict"] == "fail" and not row["reason"] and err.strip():
            row["reason"] = err.strip().splitlines()[-1][:200]
        results.append(row)

    passed = sum(1 for r in results if r["verdict"] == "pass")
    partial = sum(1 for r in results if r["verdict"] == "partial")
    secs = [r["seconds"] for r in results if isinstance(r.get("seconds"), (int, float))]
    rate = (100.0 * (passed + partial) / len(results)) if results else 0.0
    strict_rate = (100.0 * passed / len(results)) if results else 0.0
    doc = envelope("eval-report", ok=rate >= args.min_pass_rate,
                   exit_reason="ok" if rate >= args.min_pass_rate else "below-floor",
                   scenarios=results,
                   count=len(results), passed=passed, partial=partial,
                   failed=len(results) - passed - partial,
                   pass_rate=round(rate, 2), strict_pass_rate=round(strict_rate, 2),
                   min_pass_rate=args.min_pass_rate,
                   p50_seconds=round(statistics.median(secs), 2) if secs else None,
                   p90_seconds=round(percentile(secs, 90), 2) if secs else None,
                   modes=sorted({r["mode"] for r in results if r.get("mode")}))
    if args.max_p90 and doc.get("p90_seconds") and doc["p90_seconds"] > args.max_p90:
        doc["ok"] = False
        doc["exit_reason"] = "p90-over-budget"

    if args.json:
        print(json.dumps(doc, indent=2, ensure_ascii=False))
    else:
        for r in results:
            print(f"{r['verdict']:8} {r['name']:16} {r['seconds']}s {r.get('mode') or ''}")
        print(f"pass-rate {doc['pass_rate']}% (floor {args.min_pass_rate}%) "
              f"p50 {doc['p50_seconds']}s p90 {doc['p90_seconds']}s")
    return EXIT_OK if doc["ok"] else EXIT_UNMET


if __name__ == "__main__":
    sys.exit(main())
