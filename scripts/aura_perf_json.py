"""Shared machine-readable output for aura-perf CLI verbs (aura-perf#46).

One envelope, one schema (docs/schema.md): every --json stdout is a
single object with schema_version, kind, ok, exit_reason, aura,
environment, artifacts. Verbs add their own fields on top.

Exit codes (the table in `aura-perf help` and AGENTS.md):
  0 success
  1 target/workload failed, but data was captured
  2 usage error
  3 tool/permission unavailable (fix command included)
  4 target not met (autotune intend, doctor --strict)
"""
import json
import os
import subprocess
from pathlib import Path

SCHEMA_VERSION = 1
ROOT = Path(__file__).resolve().parents[1]

EXIT_OK = 0
EXIT_WORKLOAD = 1
EXIT_USAGE = 2
EXIT_UNAVAILABLE = 3
EXIT_UNMET = 4


def aura_info():
    """The Aura this run would use, and whether it is the pinned build.

    Reads baseline/aura-baseline.json; never runs the binary here (the
    entry script exports AURA_BIN / AURA_PERF_AURA_COMMIT after its own
    check). profile/doctor work without Aura: commit is null then.
    """
    commit = os.environ.get("AURA_PERF_AURA_COMMIT") or None
    pinned = None
    pin = None
    try:
        base = json.loads((ROOT / "baseline" / "aura-baseline.json").read_text())
        pin = base["aura"]["commit_sha"]
    except Exception:
        pin = None
    if commit and pin:
        pinned = commit.startswith(pin) or pin.startswith(commit)
    return {"commit": commit, "pinned": pinned, "pin": pin}


def envelope(kind, ok=True, exit_reason="ok", artifacts=None, **fields):
    doc = {
        "schema_version": SCHEMA_VERSION,
        "kind": kind,
        "ok": ok,
        "exit_reason": exit_reason,
        "aura": aura_info(),
        "artifacts": artifacts or {},
    }
    doc.update(fields)
    return doc


def emit(doc, path=None):
    """Write the envelope to a file and/or print it as the only stdout."""
    text = json.dumps(doc, indent=2, ensure_ascii=False)
    if path:
        Path(path).write_text(text + "\n", encoding="utf-8")
    return text


def fail(kind, exit_reason, code, fix=None, **fields):
    doc = envelope(kind, ok=False, exit_reason=exit_reason, **fields)
    if fix:
        doc["fix"] = fix
    print(json.dumps(doc, indent=2, ensure_ascii=False))
    raise SystemExit(code)
