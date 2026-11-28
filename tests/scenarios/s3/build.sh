#!/bin/sh
# S3: a Python target with a known linear-scan bottleneck.
# The list.index lookup inside the loop is the hot spot.
set -eu
# The artifact lands in the current directory: the judge runs this
# script with its own build directory as the cwd, so the repository
# stays clean.
cat > "slow.py" <<'PY'
import sys

def find(keys, k):
    for i, key in enumerate(keys):
        if key == k:
            return i
    return -1

def main():
    keys = [f"key{i}" for i in range(20000)]
    total = 0
    for i in range(400):
        total += find(keys, f"key{(i * 37) % 20000}")
    print(total)

main()
PY
echo "$PWD/slow.py"
