#!/usr/bin/env python3
"""doctor --json: wrap the doctor value in the shared envelope (#46)."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from aura_perf_json import envelope

value = json.loads(Path(sys.argv[1]).read_text())
code = int(sys.argv[2])
probe = value.get("probe") or {}
pe = (value.get("perms") or {}).get("perf-events") or {}


def _which(env_name, name):
    override = os.environ.get(env_name)
    if override:
        found = shutil.which(override) or (override if Path(override).is_file() else None)
        return found or None
    return shutil.which(name)


def _srcline_capable(perf):
    """Does this perf's report understand --sort srcline?

    The report help lists the available sort keys; on a stripped-down
    perf build without srcline the profile must rely on addr2line. An
    explicit override keeps tests independent of the host perf.
    """
    forced = os.environ.get("AURA_PERF_DOCTOR_SRCLINE")
    if forced in ("0", "1"):
        return forced == "1"
    if not perf:
        return False
    try:
        p = subprocess.run([perf, "report", "--help"], capture_output=True,
                           text=True, timeout=2)
    except Exception:
        return False
    out = (p.stdout or "") + (p.stderr or "")
    return "srcline" in out.lower()


perf_path = probe.get("perf") or shutil.which("perf") or ""
symbolization = {
    "srcline": _srcline_capable(perf_path),
    "addr2line": bool(_which("AURA_PERF_DOCTOR_ADDR2LINE", "addr2line")),
    "llvm_symbolizer": bool(_which("AURA_PERF_DOCTOR_LLVM_SYMBOLIZER",
                                   "llvm-symbolizer")),
    "nm": bool(_which("AURA_PERF_DOCTOR_NM", "nm")),
    "unresolved_dsos": [],
}
doc = envelope(
    "perf-doctor",
    ok=code == 0,
    exit_reason="ok" if code == 0 else ("install-failed" if code == 4 else "unmet"),
    artifacts={"value": sys.argv[1]},
    environment={
        "profile_mode": value.get("profile-mode", "no-perf"),
        "event": probe.get("event", ""),
        "requested_event": probe.get("requested_event", ""),
        "callgraph": probe.get("callgraph", ""),
        "degraded": probe.get("degraded", True),
        "degrade_reason": probe.get("reason") or None,
        "paranoid": pe.get("paranoid"),
    },
    tier=value.get("tier"),
    profile_mode=value.get("profile-mode"),
    probe=probe,
    tools=value.get("tools"),
    perms=value.get("perms"),
    sources=value.get("sources"),
    sudo=value.get("sudo"),
    installs=value.get("installs"),
    symbolization=symbolization,
    fix=probe.get("fix") if probe.get("mode") in ("no-perf", "unavailable") else None,
)
print(json.dumps(doc, indent=2, ensure_ascii=False))
