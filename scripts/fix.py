#!/usr/bin/env python3
"""aura-perf fix (aura-perf#52, #54): one command from an Aura target
to a closed optimization loop, without a handwritten spec or worker.

  aura-perf fix --target FILE.aura --cmd 'aura FILE.aura' [--budget N]
                [--goal 'faster>=30%'] [--out DIR] [--json]

What it does:
1. Baseline: runs the command once; its stdout is the target's
   observable behavior.
2. Seed: the target's source is transformed into a seed the runtime can
   measure — every (display X) becomes a captured value, and a kernel
   define runs the program's own entry call and returns that value. The
   target's defines stay untouched, so they stay rebindable.
3. Oracle: the value the kernel produced at baseline. A candidate must
   reproduce it exactly: the target's own output is the checksum.
4. Regions/catalog: the target's defines become the timed regions; the
   rule proposer offers memoizing candidates for them.
5. Spec: writes out/spec.generated.aura — a plain spec an expert can
   edit and re-run with `aura-perf autotune out/spec.generated.aura`.
6. Loop: runs the runtime's autotune on that spec (rule proposer by
   default, model proposer when LLM_* is set) and reports the verdict.

Exit codes: 0 intend met; 4 not met; 2 usage; 3 tool unavailable.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from aura_perf_json import envelope
import aura_source as A


def run(cmd, timeout=120, cwd=None, env=None):
    try:
        p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True,
                           text=True, timeout=timeout, cwd=cwd, env=env)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def json_to_aura(value):
    """A JSON value as an Aura literal."""
    if value is None:
        return "#f"
    if value is True:
        return "#t"
    if value is False:
        return "#f"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return "(list " + " ".join(json_to_aura(v) for v in value) + ")"
    return "#f"


def aura_env():
    aura = os.environ.get("AURA_BIN") or "aura"
    env = dict(os.environ)
    lib = str(Path(aura).parent.parent / "lib")
    env["AURA_PATH"] = str(ROOT) + (":" + lib if Path(lib).is_dir() else "") + \
        (":" + env["AURA_PATH"] if env.get("AURA_PATH") else "")
    env["AURA_SANDBOX"] = "off"
    return aura, env


def baseline_value(aura, env, workdir, seed_text):
    """The kernel's value on the untouched seed: the oracle."""
    probe = workdir / "baseline.aura"
    probe.write_text(seed_text +
                     f'(display "VALUE:") (display (json-encode ({A.KERNEL} (list)))) (newline)\n')
    rc, out, err = run([aura, "--preset", "dev", str(probe)], timeout=180, env=env)
    if rc != 0:
        return None
    # The target's own output may print a newline before the value, so
    # take everything after the marker, not one line.
    idx = out.find("VALUE:")
    if idx < 0:
        return None
    return out[idx + len("VALUE:"):].strip()


def main():
    args = sys.argv[1:]
    target, cmd, out, budget, as_json, goal = None, None, "out", 4, False, 30
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--target":
            target = args[i + 1]; i += 2
        elif a == "--cmd":
            cmd = args[i + 1]; i += 2
        elif a == "--out":
            out = args[i + 1]; i += 2
        elif a == "--budget":
            budget = int(args[i + 1]); i += 2
        elif a == "--goal":
            goal = int("".join(c for c in args[i + 1] if c.isdigit()) or 30); i += 2
        elif a == "--json":
            as_json = True; i += 1
        elif a == "--text":
            as_json = False; i += 1
        else:
            print(f"fix: unknown flag {a}", file=sys.stderr)
            return 2
    if not target or not cmd:
        print("fix: give --target FILE.aura and --cmd 'aura FILE.aura'", file=sys.stderr)
        return 2
    src = Path(target)
    if not src.is_file():
        print(f"fix: no such target: {target}", file=sys.stderr)
        return 2

    outp = Path(out)
    outp.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    # 1. baseline: the target's observable output
    rc, stdout, stderr = run(cmd, timeout=120)
    if rc == 124:
        print("fix: the target command timed out", file=sys.stderr)
        return 3
    (outp / "target-baseline.json").write_text(json.dumps(
        {"command": cmd, "stdout": stdout, "stderr": stderr, "exit": rc}, indent=2))

    # 2. the seed the runtime can measure
    source = src.read_text()
    tr = A.transform(source)
    if not tr:
        print("fix: the target does not display a value; the runtime needs one "
              "to be the oracle", file=sys.stderr)
        return 3
    seed = outp / "target-seed.aura"
    seed.write_text(tr["seed"])

    # 3. the oracle: the value the kernel produced at baseline
    aura, env = aura_env()
    value_json = baseline_value(aura, env, outp, tr["seed"])
    if value_json is None:
        print("fix: the target's kernel could not be measured", file=sys.stderr)
        return 3
    try:
        value = json.loads(value_json)
    except Exception:
        value = value_json
    oracle_lit = json_to_aura(value)

    # 4+5. the generated spec
    spec = outp / "spec.generated.aura"
    spec.write_text(generated_spec(spec, src, seed, outp, tr, oracle_lit, goal, budget))

    # 6. the closed loop
    env["AURA_PERF_OUT"] = str(outp.resolve())
    env["AURA_PERF_WORKER"] = str(ROOT / "lib" / "perf" / "worker" / "generic.aura")
    run([aura, "--preset", "dev", "--grant", "exec", str(spec)], timeout=900, env=env)

    report = outp / "report.txt"
    report_text = report.read_text() if report.is_file() else ""
    verdict = report_text.splitlines()[0] if report_text else ""
    if "target-unmeasurable" in report_text:
        message = ("fix: the target cannot be measured: baseline samples are 0 ms; "
                   "give the kernel a non-empty workload or write a spec by hand "
                   f"(see {spec})")
        doc = envelope("fix-summary", ok=False, exit_reason="target-unmeasurable",
                       artifacts={"spec": str(spec), "seed": str(seed),
                                  "baseline": str(outp / "target-baseline.json"),
                                  "report": str(report)},
                       verdict=verdict, intend_met=0, target=str(src),
                       command=cmd, kernel=tr["kernel"],
                       defines=[d["name"] for d in tr["defines"]][:20],
                       budget=budget, seconds=round(time.time() - t0, 2),
                       fix=message)
        if as_json:
            print(json.dumps(doc, indent=2, ensure_ascii=False))
        else:
            print(message, file=sys.stderr)
            print(f"spec: {spec}")
        return 3
    met = "intend-met=1" in verdict
    doc = envelope("fix-summary", ok=met,
                   exit_reason="ok" if met else "intend-unmet",
                   artifacts={"spec": str(spec), "seed": str(seed),
                              "baseline": str(outp / "target-baseline.json"),
                              "report": str(report)},
                   verdict=verdict, intend_met=1 if met else 0,
                   target=str(src), command=cmd, kernel=tr["kernel"],
                   defines=[d["name"] for d in tr["defines"]][:20], budget=budget,
                   seconds=round(time.time() - t0, 2))
    if as_json:
        print(json.dumps(doc, indent=2, ensure_ascii=False))
    else:
        print(verdict or "fix: no verdict")
        print(f"spec: {spec}")
    return 0 if met else 4


def generated_spec(spec, src, seed, outp, tr, oracle_lit, goal, budget):
    """A plain Aura spec the expert can edit and re-run.

    The kernel is the generated perf-perf-kernel: it runs the target's
    own entry call and returns the value the target displayed. The
    oracle is that value at baseline. The catalog holds the rule
    proposer's memoizing candidates for the target's defines.
    """
    defs = tr["defines"]
    regions = "\n".join(
        f'         (hash "name" "{d["name"]}" "calls" 1'
        f' "stack" (list "{tr["kernel"]}" "{d["name"]}")'
        f' "thunk" (lambda () ({d["name"]} (list))))'
        for d in defs[:8] if len(d["params"]) == 1)
    catalog = A.catalog_entries(defs)
    order = " ".join(f'"{c["id"]}"' for c in catalog) or '"none"'
    cats = "\n".join(
        f'         (hash "id" "{c["id"]}" "target" "{c["target"]}"'
        f' "genome" {json.dumps(c["genome"])}'
        f' "thought" {json.dumps(c["thought"])}'
        f' "expect" "{c["expect"]}" "counter" "{c["counter"]}")'
        for c in catalog)
    return f'''; Generated by `aura-perf fix` (aura-perf#52). Edit it and re-run:
;   aura-perf autotune {spec}
; The kernel runs the target's own entry call and returns the value the
; target displayed; the oracle is that value at baseline. A candidate
; must reproduce it: the target's own output is the checksum.
(require "lib/perf/loop" all:)
(require "lib/perf/util" all:)
(require "lib/perf/score" all:)

(define result
  (perf:autotune
   (hash "seed-path" "{Path(seed).resolve()}"
         "worker" "{ROOT / 'lib/perf/worker/generic.aura'}"
         "target" "{tr["kernel"]}"
         "kernel" "{tr["kernel"]}"
         "out-dir" "{outp.resolve()}"
         "label" "{src.name}"
         "heldout-n" 8 "repeats" 3 "profile-repeats" 1
         "screen-n" 4 "screen-slack-ms" 5
         "count-defines" #t
         "require-measurable" #t
         "min-speedup-pct" {goal}
         "intend" (hash "min-faster-pct" {goal} "checksum" #t "budget" {budget}
                        "protected" '())
         "genes" (list (hash "id" "gene-rule" "ratio" 2 "actionable-ms" 1
                             "per-round" 2
                             "order" (list {order})))
         "inputs" (lambda (n) (perf:range n))
         "oracle" (lambda (xs) {oracle_lit})
         "call" (lambda (xs) ({tr["kernel"]} xs))
         "regions-fn" (lambda ()
                        (list
{regions}))
         "catalog" (list
{cats}))))
(exit (if (and (hash? result) (= (hash-ref result "intend-met" 0) 1)) 0 1))
'''


if __name__ == "__main__":
    sys.exit(main())
