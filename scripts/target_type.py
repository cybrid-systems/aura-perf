#!/usr/bin/env python3
"""Target-type adapters (aura-perf#56).

`diagnose` on a Python target needs a Python sampler (py-spy when it is
there, perf with the interpreter's own frames otherwise); a kernel or
system-level question needs the USE method first, because perf's user
space samples say nothing about scheduler, IO or memory pressure.

  python3 scripts/target_type.py detect CMD...        -> json
  python3 scripts/target_type.py python-sampler        -> json
  python3 scripts/target_type.py system-advice         -> json
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(cmd, timeout=60):
    try:
        p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True,
                           text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except Exception:
        return 1, "", ""


def detect(argv):
    """What kind of target is this? -> {type, reason, commands}"""
    if not argv:
        return {"type": "unknown", "reason": "no command given",
                "commands": argv}
    cmd = argv[0]
    path = Path(cmd)
    # A script file decides it.
    if path.suffix == ".py" or (path.is_file() and path.read_text(errors="replace")[:200]
                                .lstrip().startswith("#!")) and "python" in \
            path.read_text(errors="replace")[:200]:
        return {"type": "python", "reason": "the target is a Python script",
                "commands": argv}
    if path.suffix == ".aura":
        return {"type": "aura", "reason": "the target is an Aura program",
                "commands": argv}
    # An interpreter decides it.
    base = Path(cmd).name
    if base.startswith("python"):
        return {"type": "python", "reason": f"{base} runs Python code",
                "commands": argv}
    if base == "aura":
        return {"type": "aura", "reason": "the aura binary runs Aura code",
                "commands": argv}
    if base in ("systemctl", "journalctl", "dmesg", "top", "vmstat", "iostat"):
        return {"type": "system", "reason": f"{base} answers a system-level question",
                "commands": argv}
    return {"type": "native", "reason": "an ordinary native program",
            "commands": argv}


def python_sampler():
    """What can sample a Python target here?"""
    spy = shutil.which("py-spy")
    perf = shutil.which("perf")
    out = {"py-spy": bool(spy), "perf": bool(perf),
           "perf_python": False, "advice": []}
    if perf:
        rc, so, se = run(f"{perf} record -e cpu-clock:u -- true", timeout=30)
        out["perf_python"] = rc == 0
    if spy:
        out["command"] = f"{spy} record -- python3 <script>"
    else:
        out["advice"].append(
            "install py-spy (pip install py-spy) for Python line numbers; "
            "without it the hotspots stay at the interpreter's frames")
    if perf and not out["perf_python"]:
        out["advice"].append(
            "perf cannot sample this interpreter's frames here "
            "(perf_event_paranoid); the diagnosis will name the interpreter, "
            "not the script")
    return out


def system_advice():
    """What the USE method says, and which permission each source needs."""
    return {
        "method": "use",
        "command": "aura-perf use",
        "reads": ["/proc/stat", "/proc/meminfo", "/proc/pressure/*"],
        "needs": {
            "sched": "sudo sysctl -w kernel.perf_event_paranoid=1 (perf sched)",
            "trace": "sudo mount -t tracefs tracefs /sys/kernel/tracing",
            "offcpu": "sudo bpftrace -e 'profile-ht' -p PID (bpf needs CAP_BPF)",
        },
        "advice": [
            "start with `aura-perf use`: CPU, memory, IO and scheduler pressure "
            "come from /proc and need no permission",
            "a kernel-side question needs tracefs or bpf: both are privileged, "
            "and `aura-perf doctor --json` names the exact command",
        ],
    }


def main():
    if len(sys.argv) < 2:
        print("usage: target_type.py detect CMD... | python-sampler | system-advice",
              file=sys.stderr)
        return 2
    mode = sys.argv[1]
    if mode == "detect":
        print(json.dumps(detect(sys.argv[2:]), indent=2))
    elif mode == "python-sampler":
        print(json.dumps(python_sampler(), indent=2))
    elif mode == "system-advice":
        print(json.dumps(system_advice(), indent=2))
    else:
        print(f"target_type: unknown mode {mode}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
