#!/usr/bin/env python3
"""autotune --json: one envelope from out/summary.json (aura-perf#46)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from aura_perf_json import envelope

out = Path(sys.argv[1])
rc = int(sys.argv[2])
summary = {}
sp = out / "summary.json"
if sp.is_file():
    try:
        summary = json.loads(sp.read_text())
    except Exception:
        summary = {}
met = summary.get("intend-met", 0) == 1
if rc == 0:
    reason = "ok"
elif rc == 4 and summary.get("exit_reason") == "target-unmeasurable":
    reason = "target-unmeasurable"
else:
    reason = "intend-unmet" if rc == 4 else "runtime-error"
doc = envelope(
    "autotune-summary",
    ok=rc == 0,
    exit_reason=reason,
    artifacts={"report": str(out / "report.txt"),
               "summary": str(sp),
               "evidence": str(out / "evidence.json"),
               "log": str(out / "aura.log")},
    **{k: v for k, v in summary.items()
       if k not in ("schema_version", "kind", "ok", "exit_reason", "aura")},
)
print(json.dumps(doc, indent=2, ensure_ascii=False))
