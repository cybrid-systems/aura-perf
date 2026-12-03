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
import json
import os
import shutil
import subprocess
import sys
import tempfile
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

    shutil.rmtree(tmp, ignore_errors=True)
    return fail


if __name__ == "__main__":
    sys.exit(main())
