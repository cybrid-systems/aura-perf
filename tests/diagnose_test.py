#!/usr/bin/env python3
"""aura-perf diagnose on a server profile: the kernel/user split and the
ranked candidate sites.

A server spends most of its samples in the kernel (the syscall and
softirq path), so the top row of the profile is a kernel symbol nobody
can edit.  The diagnosis must therefore name a frame of the target's
own code as the bottleneck, report how much of the profile is kernel
time against user time, and hand back the candidate sites ranked.

Hermetic: a fake perf writes a fixed report, so no PMU and no
permission are needed.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin" / "aura-perf"

# A server-shaped report: kernel socket path on top, the target's own
# code underneath.  The user rows carry a source line, so the
# diagnosis can name a file:line edit site.
REPORT = """# Overhead  DSO  Symbol  Source
#
    33.40%  [kernel.kallsyms]  sock_def_readable
     5.50%  [kernel.kallsyms]  __arm64_sys_epoll_pwait
     1.00%  [kernel.kallsyms]  handle_softirqs
     6.30%  libaura_redis_core.so  key_eq_hashed  ar_core.c:423
     4.50%  libaura_redis_core.so  parse_command  ar_server.c:6627
"""


def fake_perf(tmp):
    p = Path(tmp) / "perf-server"
    p.write_text("""#!/bin/sh
out=""
prev=""
for a in "$@"; do
  if [ "$prev" = "-o" ]; then out="$a"; fi
  prev="$a"
done
case "$1" in
  stat) exit 0 ;;
  record)
    printf 'fake perf data\\n' > "$out"
    exit 0
    ;;
  report)
    cat <<'EOF'
%s
EOF
    exit 0
    ;;
esac
exit 0
""" % REPORT)
    p.chmod(0o755)
    return p


def slow_perf(tmp):
    """A perf whose srcline/callgraph reports hang beyond the budget."""
    p = Path(tmp) / "perf-server-slow"
    p.write_text("""#!/bin/sh
out=""
prev=""
for a in "$@"; do
  if [ "$prev" = "-o" ]; then out="$a"; fi
  prev="$a"
done
case "$1" in
  stat) exit 0 ;;
  record)
    printf 'fake perf data\\n' > "$out"
    exit 0 ;;
  report)
    case "$*" in
      *srcline*|*graph*) sleep 5 ;;
      *) cat <<'EOF'
__REPORT__
EOF
        ;;
    esac
    exit 0 ;;
esac
exit 0
""".replace("__REPORT__", REPORT))
    p.chmod(0o755)
    return p


def main():
    tmp = Path(tempfile.mkdtemp(prefix="aura-perf-diag-"))
    fail = 0

    def check(name, ok, detail=""):
        nonlocal fail
        if ok:
            print("ok diagnose: " + name)
        else:
            print("FAIL diagnose: " + name)
            if detail:
                print("   " + detail)
            fail += 1

    perf = fake_perf(tmp)
    out = tmp / "out"
    env = dict(os.environ)
    env["PERF_BIN"] = str(perf)
    env["AURA_PERF_NO_INSTALLED"] = "1"
    r = subprocess.run([str(BIN), "diagnose", "--seconds", "5",
                        "--out", str(out), "--json", "--", "true"],
                       cwd=ROOT, env=env, capture_output=True, text=True,
                       timeout=120)
    check("diagnose runs", r.returncode in (0, 3),
          "rc=%s %s" % (r.returncode, r.stderr[-400:]))
    if r.returncode == 3:
        # No Aura on this host: the envelope still carries the failure.
        print("skip diagnose: no Aura to run the rule libraries")
        shutil.rmtree(tmp, ignore_errors=True)
        return fail

    try:
        doc = json.loads(r.stdout)
    except Exception as e:
        print("FAIL diagnose: the envelope is one JSON object (%s)" % e)
        shutil.rmtree(tmp, ignore_errors=True)
        return 1

    b = doc.get("bottleneck", {})
    check("the bottleneck is not a kernel symbol",
          not str(b.get("symbol") or "").startswith("sock_def"),
          json.dumps(b.get("symbol")))
    check("the bottleneck names the target's own code",
          b.get("file") == "ar_core.c" and b.get("line") == 423,
          json.dumps(b))
    check("the class names the socket path",
          b.get("class") == "network-io-bound", json.dumps(b.get("class")))
    check("the kernel/user split is reported",
          isinstance(b.get("kernel_share_pct"), (int, float))
          and isinstance(b.get("user_share_pct"), (int, float))
          and b["kernel_share_pct"] > b["user_share_pct"],
          json.dumps(b))

    hyps = doc.get("hypotheses") or []
    check("there is more than one candidate site", len(hyps) >= 2,
          json.dumps(hyps))
    check("the sites are ranked hottest first",
          [h.get("rank") for h in hyps] == list(range(1, len(hyps) + 1)),
          json.dumps([h.get("rank") for h in hyps]))
    check("every site is in the target's own code",
          all(h.get("edit_site") and "kernel" not in str(h.get("edit_site"))
              for h in hyps),
          json.dumps([h.get("edit_site") for h in hyps]))
    check("the top site is the hottest one",
          hyps and hyps[0].get("symbol") == "key_eq_hashed",
          json.dumps(hyps[:1]))
    check("the change names the syscalls per request",
          hyps and "syscall" in str(hyps[0].get("change", "")).lower(),
          json.dumps(hyps[:1]))

    # The classification reads shares, so it needs every row, not the
    # head of the table: a target whose cost is spread over many frames
    # never reaches its share threshold on the top rows alone. The
    # diagnosis must therefore see the whole symbol table.
    sym = out / "symbols.json"
    prof = out / "profile.json"
    if sym.is_file() and prof.is_file():
        allrows = json.loads(sym.read_text()).get("rows") or []
        top = json.loads(prof.read_text()).get("top") or []
        check("the profile keeps the whole symbol table",
              len(top) == len(allrows),
              "top=%d rows, symbols=%d rows" % (len(top), len(allrows)))
    else:
        print("skip diagnose: no symbols.json to compare")

    # #65: a profile killed by the diagnosis budget after the quick phase
    # must be recovered from profile.json/profile.txt, not reported as
    # profile-failed / no-samples with a missing artifact.
    out_slow = tmp / "out-slow"
    env_slow = dict(env)
    env_slow.update({"PERF_BIN": str(slow_perf(tmp)),
                     "AURA_PERF_SRCLINE_TIMEOUT": "1.5",
                     "AURA_PERF_CALLGRAPH_TIMEOUT": "1.5"})
    r = subprocess.run([str(BIN), "diagnose", "--seconds", "1", "--budget", "1",
                        "--out", str(out_slow), "--json", "--", "true"],
                       cwd=ROOT, env=env_slow, capture_output=True, text=True,
                       timeout=20)
    try:
        slowdoc = json.loads(r.stdout)
    except Exception:
        slowdoc = {}
    slow_profile = out_slow / "profile.json"
    check("timed-out profile still yields a diagnosis", r.returncode == 0
          and slowdoc.get("ok") is True and slowdoc.get("exit_reason") == "ok",
          "rc=%s %s" % (r.returncode, (r.stdout + r.stderr)[:800]))
    check("recovered profile artifact exists",
          slowdoc.get("artifacts", {}).get("profile") == str(slow_profile)
          and slow_profile.is_file(),
          json.dumps(slowdoc.get("artifacts")))
    slow_unknowns = slowdoc.get("unknowns") or []
    check("timeout is recorded without false no-samples",
          "profile-timeout" in slow_unknowns and "no-samples" not in slow_unknowns,
          json.dumps(slow_unknowns))
    check("timed-out diagnosis still names a bottleneck",
          bool((slowdoc.get("bottleneck") or {}).get("symbol")),
          json.dumps(slowdoc.get("bottleneck")))

    # #65/#67: --quick is passed through to profile and skips the heavy
    # symbolization passes.
    out_q = tmp / "out-diag-quick"
    t0 = time.time()
    r = subprocess.run([str(BIN), "diagnose", "--seconds", "1", "--budget", "10",
                        "--quick", "--out", str(out_q), "--json", "--", "true"],
                       cwd=ROOT, env=env_slow, capture_output=True, text=True,
                       timeout=20)
    elapsed_q = time.time() - t0
    try:
        qdoc = json.loads(r.stdout)
    except Exception:
        qdoc = {}
    qprofile = out_q / "profile.json"
    qprof_doc = json.loads(qprofile.read_text()) if qprofile.is_file() else {}
    check("diagnose --quick completes without heavy expansion",
          r.returncode == 0 and elapsed_q < 5 and qdoc.get("ok") is True,
          "elapsed=%.2s rc=%s %s" % (elapsed_q, r.returncode, (r.stdout + r.stderr)[:500]))
    check("diagnose --quick profile records skipped stages",
          qprof_doc.get("quick") is True
          and "srcline-skipped" in (qprof_doc.get("unknowns") or [])
          and "callers-skipped" in (qprof_doc.get("unknowns") or []),
          json.dumps(qprof_doc.get("unknowns")))

    # #65: recover_profile rebuilds a minimal profile.json from profile.txt
    # and perf.data when profile.json was never written.
    out_fb = tmp / "out-fallback"
    out_fb.mkdir(parents=True, exist_ok=True)
    (out_fb / "profile.txt").write_text(
        "native-profile\n"
        "profile-mode: none event=cpu-clock degraded=true\n"
        "data: perf.data\n"
        "\nTop self symbols (perf report, no children):\n"
        "# overhead  symbol\n"
        "    55.00%  [.] key_eq_hashed\n"
        "    45.00%  [.] parse_command\n"
        "\nDSO summary:\n"
        "# overhead  dso\n"
        "    55.00%  libaura_redis_core.so\n")
    (out_fb / "perf.data").write_bytes(b"data")
    spec = importlib.util.spec_from_file_location(
        "diagnose_mod", ROOT / "scripts" / "diagnose.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fbdoc = mod.recover_profile(out_fb, 124)
    fb_profile = out_fb / "profile.json"
    check("recover_profile builds profile.json from profile.txt",
          isinstance(fbdoc, dict) and fb_profile.is_file()
          and (fbdoc.get("top") or [{}])[0].get("symbol") == "key_eq_hashed",
          json.dumps(fbdoc)[:600])
    check("recovered unknowns name the timeout, not no-samples",
          "profile-timeout" in (fbdoc.get("unknowns") or [])
          and "no-samples" not in (fbdoc.get("unknowns") or [])
          and fbdoc.get("artifacts", {}).get("profile") == str(fb_profile),
          json.dumps(fbdoc.get("unknowns")) + json.dumps(fbdoc.get("artifacts")))

    shutil.rmtree(tmp, ignore_errors=True)
    return fail


if __name__ == "__main__":
    sys.exit(main())
