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
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from aura_perf_json import envelope


def run(cmd, timeout=120, cwd=None, env=None):
    try:
        p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True,
                           text=True, timeout=timeout, cwd=cwd, env=env)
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


def classify_and_hypothesize(rows, plt, cmd, baseline, spe=None):
    """Run the Aura rule libraries; fall back to unknown on any failure."""
    payload = json.dumps({"rows": rows, "plt": plt, "cmd": cmd,
                          "baseline": baseline, "spe": spe})
    expr = f"""(begin
  (require "lib/perf/classify" all:)
  (require "lib/perf/hypothesize" all:)
  (require "lib/perf/util" all:)
  (define in (json-parse {json.dumps(payload)}))
  (define rows (hash-ref in "rows" '()))
  (define plt (hash-ref in "plt" '()))
  (define cls (perf:classify rows plt (hash-ref in "spe" #f)))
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


def parse_spe_output(text):
    """Turn `aura-perf spe` text lines into the hash classify reads."""
    doc = {"available": False, "event": "", "samples": -1,
           "avg-weight": -1, "lost": -1, "rows": []}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("spe "):
            fields = {}
            for tok in line.split():
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    fields[k] = v
            doc["event"] = fields.get("event", "")
            for key in ("samples", "lost"):
                try:
                    doc[key] = int(fields[key])
                except (KeyError, ValueError):
                    pass
            try:
                doc["avg-weight"] = float(fields["avg-weight"])
            except (KeyError, ValueError):
                pass
        elif line.startswith("spesym "):
            parts = line.split()
            if len(parts) < 5:
                continue
            symbol = " ".join(parts[1:-3])
            fields = {}
            for tok in parts[-3:]:
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    fields[k] = v
            row = {"symbol": symbol}
            for key, cast in (("samples", int), ("overhead-pct", float),
                              ("weight", float)):
                try:
                    row[key] = cast(fields[key])
                except (KeyError, ValueError):
                    row[key] = -1
            doc["rows"].append(row)
    doc["available"] = doc["samples"] > 0 and bool(doc["rows"])
    return doc


def spe_reason(text, stderr):
    for line in (text + "\n" + stderr).splitlines():
        if line.startswith("spe ") and "reason=" in line:
            for tok in line.split():
                if tok.startswith("reason="):
                    return tok.split("=", 1)[1]
    return ""


def collect_spe(cmd, pid, seconds, outp, budget, t0):
    """Run the SPE evidence pass. Absence is data, never a diagnosis failure."""
    remaining = int(budget - (time.time() - t0))
    if remaining <= 1:
        return {"available": False, "reason": "budget",
                "event": "", "samples": -1, "avg-weight": -1,
                "lost": -1, "rows": [], "artifacts": {}}
    args = [str(ROOT / "bin" / "aura-perf"), "spe"]
    if pid:
        args += ["--pid", str(pid), "--seconds", str(min(seconds, remaining))]
    else:
        args += ["--"] + cmd
    env = dict(os.environ)
    env["AURA_PERF_OUT"] = str(Path(outp).resolve())
    rc, out, err = run(args, timeout=remaining, env=env)
    doc = parse_spe_output(out)
    doc["exit_code"] = rc
    if doc["available"]:
        doc["reason"] = ""
    else:
        doc["reason"] = (spe_reason(out, err)
                         or ("timeout" if rc == 124 else
                             "permission" if rc == 4 else
                             "no-spe" if rc == 3 else "spe-failed"))
    artifacts = {}
    for key, name in (("spe_report", "spe.txt"), ("spe_data", "spe.data"),
                      ("spe_log", "spe.log")):
        path = Path(outp) / name
        if path.is_file():
            artifacts[key] = str(path)
    doc["artifacts"] = artifacts
    return doc


USAGE = """usage: aura-perf diagnose [options] -- COMMAND [ARGS...]
       aura-perf diagnose --pid PID [options]

One command from target to bottleneck + location + class + hypotheses.

Options:
  --seconds N        sampling window in seconds (default 8)
  --out DIR          output directory (default out)
  --pid PID          attach to a running process instead of launching
  --json             print one JSON envelope on stdout
  --budget S         overall diagnosis budget in seconds (default 60)
  --quick            fast mode: skip heavy srcline/call-graph expansion
  --no-callgraph     record/symbolize without call-graph caller expansion
  --rate RATE        perf sampling frequency in Hz (default 999)
  -h, --help         show this help

Use `--` before the target command and its arguments.
Exit codes: 0 ok; 1 workload failed but data captured; 2 usage;
3 tool/permission unavailable.
"""


def usage_error(message):
    print(f"diagnose: {message}", file=sys.stderr)
    print(USAGE, file=sys.stderr, end="")
    return 2


def parse_positive_int(flag, raw):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _read_json_file(path):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else None
    except Exception:
        return None


def _parse_profile_txt(text):
    """Rows from profile.txt's Top self symbols section (fallback)."""
    rows = []
    in_top = False
    for line in text.splitlines():
        if line.startswith("Top self symbols"):
            in_top = True
            continue
        if line.startswith("DSO summary"):
            break
        if not in_top or line.lstrip().startswith("#"):
            continue
        m = re.match(r"\s*([0-9.]+)%\s+(.*)$", line)
        if not m:
            continue
        rest = m.group(2).strip()
        parts = [p.strip() for p in re.split(r"\s{2,}", rest) if p.strip()]
        sym = parts[0] if parts else rest
        sym = re.sub(r"^\[[^\]]+\]\s*", "", sym).strip()
        if not sym:
            continue
        rows.append({"overhead_pct": float(m.group(1)), "dso": None,
                     "symbol": sym, "symbol_short": sym.split("(")[0],
                     "addr": None, "file": None, "line": None, "offset": None,
                     "source": None, "inlined_into": [], "callers": []})
        if len(rows) >= 30:
            break
    return rows


def _probe_environment(outp):
    probe = _read_json_file(Path(outp) / "probe.json") or {}
    return {"perf": probe.get("perf"),
            "profile_mode": probe.get("mode"),
            "event": probe.get("event"),
            "requested_event": probe.get("requested_event"),
            "callgraph": probe.get("callgraph"),
            "degraded": probe.get("degraded", True),
            "degrade_reason": probe.get("reason") or None,
            "paranoid": probe.get("paranoid")}


def recover_profile(outp, rc):
    """Build/use a minimal profile.json from artifacts after a failed profile.

    Returns the profile document, or None when no evidence exists on disk.
    Never reports no-samples or a missing artifacts.profile path when a
    profile.txt / symbols.json / perf.data was already written (#65).
    """
    outp = Path(outp)
    prof_path = outp / "profile.json"
    report_path = outp / "profile.txt"
    sym_path = outp / "symbols.json"
    data_path = outp / "perf.data"
    existing = _read_json_file(prof_path) if prof_path.is_file() else None
    has_report = report_path.is_file()
    has_data = data_path.is_file() and data_path.stat().st_size > 0
    has_sym_file = sym_path.is_file()

    if existing and existing.get("top"):
        if rc == 124:
            unk = list(existing.get("unknowns") or [])
            if "profile-timeout" not in unk:
                unk.append("profile-timeout")
            existing["unknowns"] = sorted(set(unk))
            prof_path.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n")
        return existing

    if not (has_report or has_sym_file or has_data):
        return None

    sym = _read_json_file(sym_path) if has_sym_file else None
    rows = list((sym or {}).get("rows") or [])
    unknowns = list((sym or {}).get("unknowns") or [])
    plt = list((sym or {}).get("plt_calls") or [])
    if not rows and has_report:
        rows = _parse_profile_txt(report_path.read_text(encoding="utf-8", errors="replace"))
    if rc == 124:
        unknowns.append("profile-timeout")
    else:
        unknowns.append("profile-fallback")
    if not rows:
        unknowns.append("no-symbols" if has_data else "no-samples")

    env = (existing or {}).get("environment") or _probe_environment(outp)
    artifacts = {"profile": str(prof_path)}
    for key, path in (("report", report_path), ("symbols", sym_path),
                      ("data", data_path)):
        if path.is_file():
            artifacts[key] = str(path)
    doc = envelope("native-profile", ok=True, exit_reason="ok",
                   artifacts=artifacts, environment=env,
                   top=rows[:60], unknowns=sorted(set(unknowns)),
                   plt_calls=plt, recovered=True)
    prof_path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    return doc


def main():
    args = sys.argv[1:]
    seconds, out, pid, as_json, budget = 8, "out", None, False, 60
    quick = False
    no_callgraph = False
    rate = None
    cmd = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-h", "--help"):
            print(USAGE, end="")
            return 0
        if a in ("--seconds", "--out", "--pid", "--budget", "--rate"):
            if i + 1 >= len(args) or (args[i + 1].startswith("-") and a != "--out"):
                return usage_error(f"{a} needs a value")
            value = args[i + 1]
            if a == "--seconds":
                parsed = parse_positive_int(a, value)
                if parsed is None:
                    return usage_error("--seconds must be a positive integer")
                seconds = parsed
            elif a == "--out":
                out = value
            elif a == "--pid":
                pid = value
            elif a == "--budget":
                parsed = parse_positive_int(a, value)
                if parsed is None:
                    return usage_error("--budget must be a positive integer")
                budget = parsed
            elif a == "--rate":
                parsed = parse_positive_int(a, value)
                if parsed is None:
                    return usage_error("--rate must be a positive integer")
                rate = parsed
            i += 2
        elif a == "--json":
            as_json = True; i += 1
        elif a == "--quick":
            quick = True; i += 1
        elif a == "--no-callgraph":
            no_callgraph = True; i += 1
        elif a == "--":
            cmd = args[i + 1:]; break
        else:
            return usage_error(f"unknown flag {a}")
    if not cmd and not pid:
        return usage_error("give --pid PID or -- COMMAND")

    t0 = time.time()
    outp = Path(out)
    outp.mkdir(parents=True, exist_ok=True)

    # 1. profile with the degrade chain
    pargs = [str(ROOT / "bin" / "aura-perf"), "profile", "--seconds", str(seconds),
             "--out", str(outp), "--json"]
    if quick:
        pargs.append("--quick")
    if no_callgraph:
        pargs.append("--no-callgraph")
    if rate is not None:
        pargs += ["--rate", str(rate)]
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
        recovered = recover_profile(outp, rc)
        if recovered is not None:
            profile = recovered
        else:
            reason = profile.get("exit_reason") or (
                "profile-timeout" if rc == 124 else "profile-failed")
            unknowns = list(profile.get("unknowns") or [])
            if rc == 124 and "profile-timeout" not in unknowns:
                unknowns.append("profile-timeout")
            if not unknowns:
                unknowns.append("no-samples")
            artifacts = {}
            for key, name in (("profile", "profile.json"),
                              ("report", "profile.txt"),
                              ("symbols", "symbols.json"),
                              ("data", "perf.data")):
                path = outp / name
                if path.is_file() and (name != "profile.json" or path.stat().st_size > 0):
                    artifacts[key] = str(path)
            doc = envelope("diagnosis", ok=False, exit_reason=reason,
                           artifacts=artifacts,
                           unknowns=sorted(set(unknowns)),
                           fix=profile.get("fix", "aura-perf doctor --json"))
            print(json.dumps(doc, indent=2))
            return 3

    prof_path = outp / "profile.json"
    if not prof_path.is_file():
        prof_path.write_text(json.dumps(profile, indent=2, ensure_ascii=False) + "\n")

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

    # When the stack profile cannot name a class, ask the hardware for
    # load latency. This is a second opinion for `unknown`, not a new
    # default cost on every diagnosis; a matched rule keeps its class.
    spe = None
    if (ch is not None
            and (ch.get("class") or {}).get("class") == "unknown"
            and target.get("type") == "native"
            and (cmd or pid)):
        spe = collect_spe(cmd, pid, seconds, outp, budget, t0)
        if spe.get("available"):
            ch_spe = classify_and_hypothesize(rows, plt, cmdstr, baseline, spe)
            if ch_spe is not None and (ch_spe.get("class") or {}).get("class") != "unknown":
                ch = ch_spe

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

    evidence = {"top": rows[:12],
                "degraded": profile.get("environment", {}).get("degraded", True)}
    artifacts = {"profile": str(outp / "profile.json"),
                 "diagnosis": str(outp / "diagnosis.json")}
    for key, name in (("symbols", "symbols.json"), ("report", "profile.txt"),
                      ("data", "perf.data")):
        path = outp / name
        if path.is_file():
            artifacts[key] = str(path)
    if spe is not None:
        evidence["spe"] = spe
        artifacts.update(spe.get("artifacts", {}))
    doc = envelope("diagnosis", ok=True, exit_reason="ok",
                   artifacts=artifacts,
                   environment=profile.get("environment", {}),
                   bottleneck=bottleneck,
                   evidence=evidence,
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
