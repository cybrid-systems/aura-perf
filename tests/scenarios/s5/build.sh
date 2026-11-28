#!/bin/sh
# S5: an Aura target with a known quadratic loop, closed by `fix`.
set -eu
dir=$(dirname "$0")
cat > "$dir/grid.aura" <<'AURA'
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
echo "$dir/grid.aura"
