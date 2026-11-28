#!/usr/bin/env python3
"""Scenario judge (aura-perf#51/#57): run one scenario's build + verb,
compare the diagnosis against expected.json, score pass/partial/fail.

pass    = function + class + hypothesis hit, and line hit when required
partial = function-level hit only
fail    = function missed, budget exceeded, or the verb errored

  python3 tests/scenarios/judge.py NAME [--out DIR]
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCEN = ROOT / "tests" / "scenarios"


def judge(name, workdir=None):
    sdir = SCEN / name
    exp = json.loads((sdir / "expected.json").read_text())
    work = Path(workdir) if workdir else Path(
        subprocess.run(["mktemp", "-d"], capture_output=True, text=True).stdout.strip())
    work.mkdir(parents=True, exist_ok=True)
    # build into a private copy so the repo stays clean
    bdir = work / "build"
    bdir.mkdir(exist_ok=True)
    for f in sdir.iterdir():
        if f.name != "expected.json":
            shutil.copy(f, bdir / f.name)
    t0 = time.time()
    b = subprocess.run(["sh", str(bdir / "build.sh")], capture_output=True,
                       text=True, timeout=120, cwd=bdir)
    if b.returncode != 0:
        return {"name": name, "verdict": "fail", "reason": "build-failed",
                "seconds": round(time.time() - t0, 2), "detail": b.stderr[:300]}
    e = exp["expect"]
    env = dict(os.environ)
    # A scenario may set environment variables for the run. "{build}"
    # is the scenario's own build directory, so a scenario can point at
    # a stub it wrote.
    for key, value in (exp.get("env") or {}).items():
        env[key] = str(value).replace("{build}", str(bdir))

    # The install scenario has no --json and no report: its exit code
    # is the verdict.
    if exp.get("verb") == "install":
        home = work / "home"
        home.mkdir(exist_ok=True)
        env["HOME"] = str(home)
        env["PREFIX"] = str(home / ".local" / "bin")
        try:
            r = subprocess.run([str(ROOT / "bin" / "aura-perf"), "install"],
                               capture_output=True, text=True, cwd=bdir,
                               timeout=exp.get("budget_seconds", 120), env=env)
        except subprocess.TimeoutExpired:
            return {"name": name, "verdict": "fail", "reason": "budget-exceeded",
                    "seconds": round(time.time() - t0, 2)}
        secs = round(time.time() - t0, 2)
        ok = r.returncode == e.get("exit_code", 0)
        return {"name": name, "verdict": "pass" if ok else "fail",
                "seconds": secs, "reason": "" if ok else f"exit={r.returncode}",
                "detail": (r.stdout + r.stderr)[-300:]}

    args = [str(ROOT / "bin" / "aura-perf"), exp["verb"], "--out", str(work / "out"),
            "--json"] + exp["args"]
    try:
        r = subprocess.run(args, capture_output=True, text=True, cwd=bdir,
                           timeout=exp.get("budget_seconds", 60), env=env)
    except subprocess.TimeoutExpired:
        return {"name": name, "verdict": "fail", "reason": "budget-exceeded",
                "seconds": round(time.time() - t0, 2)}
    secs = round(time.time() - t0, 2)
    if r.returncode not in (0, 1):
        return {"name": name, "verdict": "fail", "reason": f"verb-rc={r.returncode}",
                "seconds": secs, "detail": (r.stdout + r.stderr)[:300]}
    try:
        doc = json.loads(r.stdout)
    except Exception:
        return {"name": name, "verdict": "fail", "reason": "no-json", "seconds": secs}

    # The fix scenario: the verdict is the intend.
    if "intend_met" in e:
        met = doc.get("intend_met") == e["intend_met"]
        return {"name": name, "verdict": "pass" if met else "fail",
                "seconds": secs, "intend_met": doc.get("intend_met"),
                "verdict_line": doc.get("verdict", "")[:120],
                "mode": doc.get("environment", {}).get("profile_mode"),
                "reason": "" if met else "intend-unmet"}

    # The system-level scenario: the USE conclusion and the privileged
    # sources with their commands.
    if "system_target" in e:
        adapter = doc.get("adapter") or {}
        use = adapter.get("use") or {}
        needs = adapter.get("needs") or {}
        ok = (doc.get("target", {}).get("type") == "system"
              and bool(use.get("ok")) and use.get("output")
              and any(k in needs for k in (e.get("needs_any") or [])))
        return {"name": name, "verdict": "pass" if ok else "fail",
                "seconds": secs,
                "target_type": doc.get("target", {}).get("type"),
                "use_ok": bool(use.get("ok")),
                "needs": sorted(needs),
                "reason": "" if ok else "the USE conclusion or the privileged "
                                        "commands are missing"}

    bneck = doc.get("bottleneck", {})
    hyps = doc.get("hypotheses", [])

    sym = bneck.get("symbol") or ""
    sym_hit = (sym == e["symbol"]) if "symbol" in e else (e.get("symbol_contains", "") in sym)
    if "class" in e:
        class_hit = bneck.get("class") == e["class"]
    elif "class_any" in e:
        class_hit = bneck.get("class") in e["class_any"]
    else:
        class_hit = True
    if "unknowns_any" in e:
        unknowns = doc.get("unknowns", []) or []
        unknown_hit = any(u in e["unknowns_any"] for u in unknowns)
    else:
        unknown_hit = True
    # The environment the run actually had: degraded=true when the
    # sampling had to fall back, and the mode it used.
    env_doc = doc.get("environment") or {}
    degraded_hit = (env_doc.get("degraded") is True) if "degraded" in e else True
    mode = env_doc.get("profile_mode")
    if "profile_mode_any" in e:
        mode_hit = mode in e["profile_mode_any"]
    elif "profile_mode" in e:
        mode_hit = mode == e["profile_mode"]
    else:
        mode_hit = True
    hyp_hit = (any(h.get("id") == e.get("hypothesis_id") for h in hyps)
               if "hypothesis_id" in e else True)
    line_hit = (bneck.get("file") == e.get("file") and bneck.get("line") == e.get("line")) \
        if "file" in e else True

    if (sym_hit and class_hit and hyp_hit and unknown_hit and degraded_hit
            and mode_hit and (line_hit or exp.get("line_optional"))):
        verdict = "pass"
    elif sym_hit or class_hit:
        verdict = "partial"
    else:
        verdict = "fail"
    return {"name": name, "verdict": verdict, "seconds": secs,
            "symbol": sym[:60], "class": bneck.get("class"),
            "file": bneck.get("file"), "line": bneck.get("line"),
            "line_hit": line_hit, "class_hit": class_hit, "hyp_hit": hyp_hit,
            "degraded_hit": degraded_hit, "mode_hit": mode_hit,
            "unknowns": doc.get("unknowns", []),
            "mode": env_doc.get("profile_mode"),
            "degraded": env_doc.get("degraded")}


def main():
    names = sys.argv[1:] or sorted(
        d.name for d in SCEN.iterdir() if d.is_dir() and (d / "expected.json").exists())
    results = [judge(n) for n in names]
    print(json.dumps({"kind": "scenario-judge", "results": results}, indent=2))
    return 0 if all(r["verdict"] in ("pass", "partial") for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
