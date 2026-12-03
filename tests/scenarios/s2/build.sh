#!/bin/sh
# S2 (aura-perf#51, aura#5638): the Aura parser's quadratic rescan.
#
# The scenario guards that parsing a large file stays LINEAR. Aura fixed
# the quadratic scan in #5638 (2026-11-28): the reader used to recount
# the line/column from byte 0 on every '(' , which is
# O(openers x file length).
#
# The expectation used to be that `split_oneshot_forms` dominates the
# profile. That function is now inlined into its caller and the scan is
# linear, so the profile no longer names it -- and requiring a symbol
# that the compiler inlines away would fail on any build that optimizes
# it. What the scenario checks now is the invariant that matters: the
# profile names a frame of the Aura parser.
#
# The file is large on purpose. The parse has to outlast the sampling
# window, or the profile is mostly startup noise and the symbol moves
# between runs: at 4000 defines the parse takes ~27ms against a 6s
# window and the top symbol was a different frame on every run. At
# 150000 defines the parse takes ~1.4s and the parser frame is stable.
#
# The nightly has symbols but no DWARF: function-level is the required
# hit, line-level is optional.
set -eu
# The artifact lands in the current directory: the judge runs this
# script with its own build directory as the cwd, so the repository
# stays clean.
python3 - "b4000.aura" <<'PY'
import sys
n = 150000
with open(sys.argv[1], "w") as f:
    for i in range(n):
        f.write(f"(define (f{i} x) (+ x {i}))\n")
    f.write("(display (f1 1))\n")
PY
echo "$PWD/b4000.aura"
