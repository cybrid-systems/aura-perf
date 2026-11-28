#!/bin/sh
# S5: an Aura target with a known quadratic loop, closed by `fix`.
set -eu
# The artifact lands in the current directory: the judge runs this
# script with its own build directory as the cwd, so the repository
# stays clean.
cat > "grid.aura" <<'AURA'
; A small Aura program with a known quadratic loop: the grid path count
; recomputes every subproblem. Memoizing the recursion is the fix.
(define (paths w h)
  (if (or (= w 0) (= h 0))
      1
      (+ (paths (- w 1) h) (paths w (- h 1)))))

(define (main w h)
  (display (paths w h))
  (newline))

(main 10 10)
AURA
echo "$PWD/grid.aura"
