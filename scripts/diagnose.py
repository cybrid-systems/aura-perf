#!/usr/bin/env python3
"""aura-perf diagnose (aura-perf#47): one command from target to
bottleneck + location + class + hypotheses with verify commands.

Orchestrates: profile (degrade chain, #42) -> symbolize (#48) ->
classify (Aura rules, #49) -> hypothesize (#50) -> one JSON envelope
(#46). Non-Aura targets get advice + verify commands, never edits.

  aura-perf diagnose [--seconds N] [--out DIR] [--json] [--budget S] -- CMD
  aura-perf diagnose --pid PID [--seconds N] [--out DIR] [--json]
"""
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from aura_perf_json import envelope


def run(cmd, timeout=120, cwd=None):
    try:
        p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True,
                           text=True, timeout=timeout, cwd=cwd)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except Exception as e:
        return 1, "", str(e)


def aura_eval(expr, timeout=60):
    aura = os.environ.get("AURA_BIN") or "aura"
    env = dict(os.environ)
    env["AURA_PATH"] = str(ROOT) + (":" + env["AURA_PATH"] if env.get("AURA_PATH") else "")
    env["AURA_SANDBOX"] = "off"
    p = subprocess.run([aura, "--preset", "dev", "-e", expr],
                       capture_output=True, text=True, timeout=timeout, env=env)
    return p.returncode, p.stdout


def classify_and_hypothesize(rows, plt, cmd, baseline):
    """Run the Aura rule libraries; fall back to unknown on any failure."""
    payload = json.dumps({"rows": rows, "plt": plt, "cmd": cmd, "baseline": baseline})
    expr = f"""(begin
  (require "lib/perf/classify" all:)
  (require "lib/perf/hypothesize" all:)
  (require "lib/perf/util" all:)
  (define in (json-parse {json.dumps(payload)}))
  (define rows (hash-ref in "rows" '()))
  (define plt (hash-ref in "plt" '()))
  (define cls (perf:classify rows plt))
  (define hyps (perf:hypothesize rows cls (hash-ref in "cmd" "") (hash-ref in "baseline" #f)))
  (display (json-encode (hash "class" cls "hypotheses" hyps))))
"""
    rc, out = aura_eval(expr)
    if rc != 0:
        return None
    # stdout may carry the preset banner line; take the last JSON line
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except Exception:
                continue
    return None


def main():
    args = sys.argv[1:]
    seconds, out, pid, as_json, budget = 8, "out", None, False, 60
    cmd = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--seconds":
            seconds = int(args[i + 1]); i += 2
        elif a == "--out":
            out = args[i + 1]; i += 2
        elif a == "--pid":
            pid = args[i + 1]; i += 2
        elif a == "--budget":
            budget = int(args[i + 1]); i += 2
        elif a == "--json":
            as_json = True; i += 1
        elif a == "--":
            cmd = args[i + 1:]; break
        else:
            print(f"diagnose: unknown flag {a}", file=sys.stderr); return 2
    if not cmd and not pid:
        print("diagnose: give --pid PID or -- COMMAND", file=sys.stderr)
        return 2

    t0 = time.time()
    outp = Path(out)
    outp.mkdir(parents=True, exist_ok=True)

    # 1. profile with the degrade chain
    pargs = [str(ROOT / "bin" / "aura-perf"), "profile", "--seconds", str(seconds),
             "--out", str(outp), "--json"]
    if pid:
        pargs += ["--pid", pid]
    else:
        pargs += ["--"] + cmd
    rc, pout, perr = run(pargs, timeout=budget)
    try:
        profile = json.loads(pout)
    except Exception:
        profile = {}
    if rc not in (0, 1) or not profile.get("top"):
        doc = envelope("diagnosis", ok=False,
                       exit_reason=profile.get("exit_reason", "profile-failed"),
                       artifacts={"profile": str(outp / "profile.json")},
                       unknowns=["no-samples"],
                       fix=profile.get("fix", "aura-perf doctor --json"))
        print(json.dumps(doc, indent=2))
        return 3

    rows = profile.get("top", [])
    plt = profile.get("plt_calls", [])
    cmdstr = " ".join(cmd) if cmd else f"pid {pid}"

    # The classification reads the SHARES, so it needs every row, not
    # the head of the table: with the top 20 rows only, a target whose
    # cost is spread over many frames (an interpreter, a runtime) never
    # reaches its share threshold and profiles as unknown. The symbolizer
    # wrote the whole table; use it.
    sympath = outp / "symbols.json"
    if sympath.is_file():
        try:
            allrows = json.loads(sympath.read_text()).get("rows") or []
            if len(allrows) > len(rows):
                rows = allrows
        except Exception:
            pass

    # 2. baseline run for the constraint/metric (launch mode only, cheap)
    baseline = None
    if cmd and time.time() - t0 < budget - 5:
        brc, bout, berr = run(cmd, timeout=min(30, max(2, budget - int(time.time() - t0))))
        if brc == 0:
            baseline = {"output_hash": hashlib.sha256(bout.encode()).hexdigest()[:16],
                        "stdout": bout[:200]}

    # 2b. what kind of target is this? A Python script needs a Python
    # sampler; a system-level question needs the USE method, not perf's
    # user-space samples (aura-perf#56).
    target = {"type": "native", "reason": ""}
    if cmd:
        rc, tout, _ = run([sys.executable, str(ROOT / "scripts" / "target_type.py"),
                           "detect"] + cmd, timeout=30)
        try:
            target = json.loads(tout)
        except Exception:
            target = {"type": "native", "reason": ""}
    adapter = None
    if target.get("type") == "python":
        rc, tout, _ = run([sys.executable, str(ROOT / "scripts" / "target_type.py"),
                           "python-sampler"], timeout=60)
        try:
            adapter = json.loads(tout)
        except Exception:
            adapter = None
    elif target.get("type") == "system":
        rc, tout, _ = run([sys.executable, str(ROOT / "scripts" / "target_type.py"),
                           "system-advice"], timeout=30)
        try:
            adapter = json.loads(tout)
        except Exception:
            adapter = None
        # A system-level question is answered by the USE method: CPU,
        # memory, IO and scheduler pressure come from /proc and need no
        # permission. The conclusion comes first; the privileged
        # samplers come with the command that enables them.
        if adapter is not None:
            urc, uout, uerr = run([str(ROOT / "bin" / "aura-perf"), "use"],
                                   timeout=60)
            adapter["use"] = {"ok": urc == 0, "output": uout[-4000:],
                              "error": uerr[-500:]}

    # 3+4. classify + hypotheses in the Aura rule libraries
    ch = classify_and_hypothesize(rows, plt, cmdstr, baseline)
    unknowns = list(profile.get("unknowns", []))
    if ch is None:
        unknowns.append("rules-unavailable")
        cls = {"class": "unknown", "class_evidence": "Aura rule libraries did not run",
               "confidence": "low", "hot": None}
        hyps = []
    else:
        cls = ch.get("class", {})
        hyps = ch.get("hypotheses", [])

    hot = cls.get("hot") or {}
    # libc comparison time belongs to the caller's lookup loop: when the
    # class is linear-scan and the hot user frame has the source line,
    # the bottleneck share includes the comparison rows it drives.
    share = hot.get("overhead_pct", 0)
    if cls.get("class") == "linear-scan":
        share = sum(r.get("overhead_pct", 0) for r in rows
                    if any(k in (r.get("symbol") or "") for k in ("strcmp", "memcmp", "strncmp"))) or share

    # The kernel/user split. On a server most samples run in the kernel
    # (the syscall and softirq path), so an agent that only sees the
    # top row cannot tell "my code is slow" from "the kernel is doing
    # the socket work". Both numbers are reported: the part a change to
    # the program can move, and the part it cannot.
    kernel_share = round(float(cls.get("kernel-share") or 0), 2)
    user_share = round(float(cls.get("user-share") or 0), 2)

    bottleneck = {"symbol": hot.get("symbol"),
                  "symbol_short": hot.get("symbol_short"),
                  "file": hot.get("file"), "line": hot.get("line"),
                  "share_pct": round(share, 2),
                  "class": cls.get("class", "unknown"),
                  "class_evidence": cls.get("class_evidence", ""),
                  "inlined_into": hot.get("inlined_into", []),
                  "callers": hot.get("callers", []),
                  "kernel_share_pct": kernel_share,
                  "user_share_pct": user_share}
    if not bottleneck["file"]:
        if any(r.get("addr") for r in rows) or (bottleneck["symbol"] and not hot.get("file")):
            if "no-debuginfo" not in unknowns:
                unknowns.append("no-debuginfo")
    # A Python target without a Python sampler: the samples are the
    # interpreter's, so the script's own line is not in the evidence.
    if target.get("type") == "python" and not (adapter or {}).get("py-spy"):
        if "python-frames-only" not in unknowns:
            unknowns.append("python-frames-only")

    doc = envelope("diagnosis", ok=True, exit_reason="ok",
                   artifacts={"profile": str(outp / "profile.json"),
                              "symbols": str(outp / "symbols.json"),
                              "diagnosis": str(outp / "diagnosis.json")},
                   environment=profile.get("environment", {}),
                   bottleneck=bottleneck,
                   evidence={"top": rows[:12], "degraded": profile.get("environment", {}).get("degraded", True)},
                   hypotheses=hyps,
                   confidence=cls.get("confidence", "low"),
                   unknowns=unknowns,
                   target=target,
                   adapter=adapter,
                   seconds=round(time.time() - t0, 2))
    (outp / "diagnosis.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    if as_json:
        print(json.dumps(doc, indent=2, ensure_ascii=False))
    else:
        b = bottleneck
        print(f"diagnose class={b['class']} symbol={b['symbol']} "
              f"site={b['file']}:{b['line']} share={b['share_pct']}%")
        for h in hyps:
            print(f"hypothesis {h['id']} edit_site={h['edit_site']} verify={h['verify']}")
        print(f"json: {outp / 'diagnosis.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
