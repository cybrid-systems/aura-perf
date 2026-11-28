#!/bin/sh
# S2 (aura-perf#51, aura#5638): the Aura parser's quadratic rescan.
# 4000 defines is enough to make split_oneshot_forms dominate while
# keeping the scenario under a minute. The nightly has symbols but no
# DWARF: function-level is the required hit, line-level is optional.
set -eu
# The artifact lands in the current directory: the judge runs this
# script with its own build directory as the cwd, so the repository
# stays clean.
python3 - "b4000.aura" <<'PY'
import sys
n = 4000
with open(sys.argv[1], "w") as f:
    for i in range(n):
        f.write(f"(define (f{i} x) (+ x {i}))\n")
    f.write("(display (f1 1))\n")
PY
echo "$PWD/b4000.aura"
