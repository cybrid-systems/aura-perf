#!/usr/bin/env python3
"""aura-perf#44: the entry validates which Aura it runs on. Pinned build:
silent, aura.pinned=true. Different build: one stderr warning and
pinned=false in the JSON. AURA_PERF_STRICT_PIN=1 refuses it (exit 3).
No Aura at all: the Aura-needing verbs say so (exit 1)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin" / "aura-perf"
PIN = json.loads((ROOT / "baseline" / "aura-baseline.json").read_text())["aura"]["commit_sha"]

def real_aura():
    raw = os.environ.get("AURA_BIN", "aura")
    p = Path(raw)
    if p.is_file():
        return p
    found = shutil.which(raw)
    return Path(found) if found else None


def fake_aura(tmp, commit, real):
    # A version shim over a real Aura: doctor still runs, but the
    # reported commit is the one under test.
    p = Path(tmp) / ("aura-" + commit[:8])
    p.write_text(f"""#!/bin/sh
if [ "$1" = "--version" ]; then echo "aura nightly ({commit})"; exit 0; fi
exec "{real}" "$@"
""")
    p.chmod(0o755)
    return p


def run(env, args):
    e = dict(os.environ)
    e.update(env)
    return subprocess.run([str(BIN), *args], cwd=ROOT, env=e,
                          capture_output=True, text=True, timeout=60)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="aura-perf-pin-"))
    fail = 0

    def check(name, ok, detail=""):
        nonlocal fail
        if ok:
            print("ok pin:", name)
        else:
            print("FAIL pin:", name)
            if detail:
                print(detail[:800])
            fail += 1

    real = real_aura()
    if not real:
        print("skip aura_pin_test: no aura binary")
        return 0
    pinned = fake_aura(tmp, PIN, real)
    other = fake_aura(tmp, "deadbeef" * 5, real)

    # doctor --json carries the commit and the pin verdict.
    r = run({"AURA_BIN": str(pinned)}, ["doctor", "--json"])
    doc = json.loads(r.stdout)
    check("pinned build is silent and pinned=true",
          doc["aura"]["commit"] == PIN and doc["aura"]["pinned"] is True
          and "not the pinned build" not in r.stderr, r.stderr)

    r = run({"AURA_BIN": str(other)}, ["doctor", "--json"])
    doc = json.loads(r.stdout)
    check("other build warns once and pinned=false",
          doc["aura"]["pinned"] is False
          and r.stderr.count("not the pinned build") == 1, r.stderr)

    r = run({"AURA_BIN": str(other), "AURA_PERF_STRICT_PIN": "1"},
            ["doctor", "--json"])
    check("strict pin refuses a different build", r.returncode == 3
          and "aura-perf install" in r.stderr, f"rc={r.returncode} {r.stderr}")

    r = run({"AURA_BIN": str(pinned), "AURA_PERF_STRICT_PIN": "1"},
            ["doctor", "--json"])
    check("strict pin accepts the pinned build", r.returncode == 0,
          f"rc={r.returncode} {r.stderr}")

    # No Aura: an Aura-needing verb is explicit.
    r = run({"AURA_BIN": "", "AURA_PERF_NO_INSTALLED": "1",
             "PATH": "/usr/bin:/bin"}, ["sysinfo"])
    check("no aura is an explicit failure", r.returncode != 0
          and "Aura nightly not found" in r.stderr, r.stderr)

    shutil.rmtree(tmp, ignore_errors=True)
    return fail


if __name__ == "__main__":
    sys.exit(main())
