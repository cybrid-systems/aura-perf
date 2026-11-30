#!/usr/bin/env python3
"""doctor --json: wrap the doctor value in the shared envelope (#46)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from aura_perf_json import envelope

value = json.loads(Path(sys.argv[1]).read_text())
code = int(sys.argv[2])
probe = value.get("probe") or {}
pe = (value.get("perms") or {}).get("perf-events") or {}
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
    fix=probe.get("fix") if probe.get("mode") in ("no-perf", "unavailable") else None,
)
print(json.dumps(doc, indent=2, ensure_ascii=False))
