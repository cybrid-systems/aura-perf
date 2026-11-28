#!/usr/bin/env python3
"""aura-perf#56: the target-type adapters. A Python script, an Aura
program and a native program take different samplers; a system-level
question takes the USE method, not perf's user-space samples."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "target_type.py"


def call(args):
    p = subprocess.run([sys.executable, str(SCRIPT)] + args, capture_output=True,
                       text=True, timeout=60)
    return p.returncode, p.stdout, p.stderr


def main():
    tmp = Path(tempfile.mkdtemp(prefix="aura-perf-target-"))
    fail = 0

    def check(name, ok, detail=""):
        nonlocal fail
        if ok:
            print("ok target-type:", name)
        else:
            print("FAIL target-type:", name)
            if detail:
                print(detail[:600])
            fail += 1

    py = tmp / "slow.py"
    py.write_text("print(1)\n")
    aura = tmp / "prog.aura"
    aura.write_text("(display 1)\n")
    native = tmp / "prog"
    native.write_text("#!/bin/sh\necho 1\n")
    native.chmod(0o755)

    rc, out, err = call(["detect", "python3", str(py)])
    doc = json.loads(out)
    check("a python script is a python target", rc == 0 and doc["type"] == "python",
          out + err)

    rc, out, err = call(["detect", str(aura)])
    doc = json.loads(out)
    check("an aura file is an aura target", rc == 0 and doc["type"] == "aura",
          out + err)

    rc, out, err = call(["detect", str(native)])
    doc = json.loads(out)
    check("a native program is a native target", rc == 0 and doc["type"] == "native",
          out + err)

    rc, out, err = call(["detect", "systemctl", "status"])
    doc = json.loads(out)
    check("a system tool is a system target", rc == 0 and doc["type"] == "system",
          out + err)

    rc, out, err = call(["python-sampler"])
    doc = json.loads(out)
    check("the python sampler names its tool and its advice",
          rc == 0 and "py-spy" in doc and "perf" in doc and doc["advice"],
          out + err)

    rc, out, err = call(["system-advice"])
    doc = json.loads(out)
    check("the system advice names use and the privileged sources",
          rc == 0 and doc["method"] == "use" and "sched" in doc["needs"]
          and "trace" in doc["needs"] and "offcpu" in doc["needs"], out + err)

    rc, out, err = call(["nope"])
    check("an unknown mode is exit 2", rc == 2, f"rc={rc} {err}")

    return fail


if __name__ == "__main__":
    sys.exit(main())
