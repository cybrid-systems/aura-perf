#!/usr/bin/env python3
"""aura-perf#46: the exit-code table, one case per code.
0 success; 1 workload failed with data; 2 usage; 3 tool/permission;
4 intend unmet. Hermetic where possible (fake perf); the 4 case runs
the real demo with an impossible floor."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin" / "aura-perf"


def stub(tmp, name, body):
    p = Path(tmp) / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(0o755)
    return p


def perf_ok(tmp):
    return stub(tmp, "perf-ok", """
case "$1" in
  stat) exit 0 ;;
  record)
    prev=""; wl=0
    for a in "$@"; do
      if [ "$prev" = "-o" ]; then printf 'data' > "$a"; fi
      if [ "$prev" = "--" ] && [ "$a" != "true" ]; then wl=1; fi
      prev=$a
    done
    if [ "$wl" = "1" ]; then exit ${WORKLOAD_RC:-0}; fi
    exit 0 ;;
  report) printf '    50.00%%  [.] work\\n'; exit 0 ;;
esac
exit 0
""")


def run(env, args, cwd=ROOT):
    e = dict(os.environ)
    e.update(env)
    return subprocess.run([str(BIN), *args], cwd=cwd, env=e,
                          capture_output=True, text=True, timeout=300)


def main():
    aura = os.environ.get("AURA_BIN") or shutil.which("aura")
    tmp = Path(tempfile.mkdtemp(prefix="aura-perf-exit-"))
    fail = 0

    def check(name, ok, detail=""):
        nonlocal fail
        if ok:
            print("ok exit-codes:", name)
        else:
            print("FAIL exit-codes:", name)
            if detail:
                print(detail[:800])
            fail += 1

    perf = perf_ok(tmp)

    # 0: a clean profile.
    r = run({"PERF_BIN": str(perf)},
            ["profile", "--seconds", "1", "--out", str(tmp / "o0"), "--json", "--", "true"])
    check("0 on success", r.returncode == 0, r.stdout + r.stderr)

    # 1: workload exits non-zero, data kept.
    r = run({"PERF_BIN": str(perf), "WORKLOAD_RC": "3"},
            ["profile", "--seconds", "1", "--out", str(tmp / "o1"), "--json", "--", "false"])
    check("1 on workload failure with data", r.returncode == 1
          and json.loads(r.stdout).get("workload_exit") == 3, r.stdout + r.stderr)

    # 2: usage.
    r = run({}, ["profile", "--seconds", "0", "--json", "--", "true"])
    check("2 on usage error", r.returncode == 2, r.stdout + r.stderr)

    # 3: tool unavailable.
    r = run({"PERF_BIN": str(tmp / "no-such-perf")},
            ["profile", "--seconds", "1", "--out", str(tmp / "o3"), "--json", "--", "true"])
    check("3 on missing tool with fix", r.returncode == 3
          and "fix" in json.loads(r.stdout), r.stdout + r.stderr)

    # 4: intend unmet. The demo with a floor nothing can reach.
    if aura:
        spec = tmp / "unmet.aura"
        spec.write_text("""(require "lib/perf/loop" all:)
(define result
  (perf:autotune
   (hash "seed-path" "examples/sum-scan/seed.aura"
         "worker" "examples/sum-scan/worker.aura"
         "target" "bench-kernel"
         "out-dir" "%s"
         "heldout-n" 2000 "repeats" 2 "profile-repeats" 1
         "screen-n" 400 "screen-slack-ms" 5
         "regions-fn" (lambda ()
                        (list (hash "name" "bench-kernel" "calls" 1 "workload" #t
                                    "stack" (list "bench-kernel")
                                    "thunk" (lambda () (bench-kernel (perf:range 2000))))))
         "min-speedup-pct" 99
         "intend" (hash "min-faster-pct" 99 "checksum" #t "budget" 1
                        "protected" (list "k-ref" "k-length"))
         "catalog"
         (list (hash "id" "redundant-pass" "target" "bench-kernel"
                     "genome" "(define (bench-kernel xs) (let loop ((ys xs) (acc 0)) (if (null? ys) acc (loop (cdr ys) (+ acc (car ys) (car ys)))))"
                     "expect" "no-speedup" "counter" "task-clock")))))
(exit (if (and (hash? result) (= (hash-ref result "intend-met" 0) 1)) 0 1))
""" % str(tmp / "o4"))
        r = run({"AURA_BIN": str(aura)}, ["autotune", str(spec), "--json"], cwd=ROOT)
        check("4 on intend unmet", r.returncode == 4, f"rc={r.returncode} {r.stdout[:300]} {r.stderr[:300]}")
    else:
        print("skip exit-codes: 4 case (no aura)")

    shutil.rmtree(tmp, ignore_errors=True)
    return fail


if __name__ == "__main__":
    sys.exit(main())
