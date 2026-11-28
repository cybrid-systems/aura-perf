#!/usr/bin/env python3
"""aura-perf#45: every `aura-perf <verb>` named in AGENTS.md and the
skill must exist in `aura-perf help`. Keeps the agent entry document
honest as verbs come and go."""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    help_text = subprocess.run([str(ROOT / "bin" / "aura-perf"), "help"],
                               capture_output=True, text=True, timeout=30).stdout
    verbs = set(re.findall(r"^\s{2}([a-z][a-z-]*)\s", help_text, re.M))
    fail = 0
    stop = {"for", "is", "skill", "available", "or", "the", "and"}
    for doc in ("AGENTS.md", "skills/aura-perf/SKILL.md"):
        text = (ROOT / doc).read_text()
        used = set(re.findall(r"aura-perf\s+([a-z][a-z-]*)", text))
        used = {v for v in used if not v.startswith("-") and v not in stop}
        for v in sorted(used):
            if v in verbs or v == "install":
                print(f"ok agents-doc: {doc} verb {v}")
            else:
                print(f"FAIL agents-doc: {doc} names unknown verb {v}")
                fail += 1
    return fail


if __name__ == "__main__":
    sys.exit(main())
