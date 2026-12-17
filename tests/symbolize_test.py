#!/usr/bin/env python3
"""aura-perf#48: the symbolizer, against a fixed perf report sample.

The sample is a real `perf report` output (dso/symbol/srcline) plus a
real call-graph excerpt, so the expectations do not depend on a
machine's perf. What is pinned here:

  - the leaf of the call-graph chain is the function the sample ran in
    (find, not main),
  - the frames above it are the callers, and the inlined ones are
    reported as inlined_into,
  - a source line comes from the srcline column and from addr2line,
  - a libc row without symbols stays unresolved instead of being named
    by guesswork.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SYMBOLIZE = ROOT / "scripts" / "symbolize.py"

# A `perf report --stdio --sort dso,symbol` excerpt: the lossless view.
REPORT = """# Overhead  Shared Object  Symbol
# ........  .................  ......................
    35.14%  libc.so.6       [.] strcmp
    14.00%  slow            [.] main
     9.88%  libc.so.6       [.] strcmp
     9.40%  slow            [.] strcmp@plt
"""

# The matching srcline view: where perf places each symbol.
SRCLINE = """# Overhead  Shared Object  Symbol                  Source:Line
# ........  .................  ......................  ................
    35.14%  libc.so.6       [.] strcmp              strcmp+172
    14.00%  slow            [.] main                slow.c:7
     9.88%  libc.so.6       [.] strcmp              strcmp+0
     9.40%  slow            [.] strcmp@plt          strcmp@plt+4
"""

# The matching call-graph excerpt: the frames of one sample, outer
# first. The leaf is the function that really ran.
GRAPH = """    74.47%  [.] strcmp
            |
            ---0x39ffffb190233b
               0xffffb190225b
               main
               add (inlined)
               find (inlined)
               strcmp

    15.33%  [.] main
            |
            ---0x39ffffb190233b
               0xffffb190225b
               main
               add (inlined)
               |
                --15.31%--find (inlined)

    9.82%  [.] strcmp@plt
            |
            ---0x39ffffb190233b
               0xffffb190225b
               main
               add (inlined)
               find (inlined)
               strcmp@plt
"""

# A fake perf: it answers the three reports the symbolizer asks for.
FAKE_PERF = """#!/bin/sh
case "$1" in
  report)
    case "$*" in
      *srcline*) cat %s ;;
      *graph*) cat %s ;;
      *) cat %s ;;
    esac
    exit 0 ;;
esac
exit 0
"""


def main():
    fail = 0

    def check(name, ok, detail=""):
        nonlocal fail
        if ok:
            print("ok symbolize:", name)
        else:
            print("FAIL symbolize:", name)
            if detail:
                print("     " + detail.replace("\n", "\n     ")[:900])
            fail += 1

    tmp = Path(tempfile.mkdtemp(prefix="aura-perf-symbolize-"))
    (tmp / "report.txt").write_text(REPORT)
    (tmp / "srcline.txt").write_text(SRCLINE)
    (tmp / "graph.txt").write_text(GRAPH)
    perf = tmp / "perf"
    perf.write_text(FAKE_PERF % (tmp / "srcline.txt", tmp / "graph.txt",
                                 tmp / "report.txt"))
    perf.chmod(0o755)
    out = tmp / "symbols.json"
    r = subprocess.run([sys.executable, str(SYMBOLIZE), str(perf), "data",
                        str(out)], capture_output=True, text=True, timeout=60)
    check("the symbolizer runs", r.returncode == 0, r.stderr[:400])
    if not out.is_file():
        return fail
    doc = json.loads(out.read_text())
    rows = doc.get("rows", [])
    by_symbol = {}
    for row in rows:
        by_symbol.setdefault(row["symbol"], row)

    # 1. the leaf of the chain is the symbol: find, not main
    find = by_symbol.get("find")
    check("the sampled leaf is the symbol (find, not main)", find is not None,
          "symbols: " + ", ".join(sorted(by_symbol)))
    if find:
        check("the leaf keeps the source line", find.get("file") == "slow.c"
              and find.get("line") == 7,
              json.dumps(find))
        check("the frames above it are the callers",
              "main" in (find.get("callers") or []),
              json.dumps(find))
        check("the inlined frames are reported as inlined",
              "add" in (find.get("inlined_into") or []),
              json.dumps(find))

    # 2. a libc row without symbols is not named by guesswork
    libc = [row for row in rows if "libc" in (row.get("dso") or "")]
    check("libc rows stay libc, not a guessed name",
          libc and all(row.get("symbol") in ("strcmp", "libc:unresolved")
                       for row in libc),
          json.dumps(libc[:2]))
    check("libc without symbols is reported as unknown",
          "libc-unresolved" in (doc.get("unknowns") or [])
          or all(row.get("symbol") == "strcmp" for row in libc),
          json.dumps(doc.get("unknowns")))

    # 3. the PLT call the target makes is visible
    check("the PLT call is visible", "strcmp" in (doc.get("plt_calls") or []),
          json.dumps(doc.get("plt_calls")))

    # 4. #66: executable rows get file:line from nm + addr2line even when
    # perf's srcline sort is unavailable.
    (tmp / "app.txt").write_text(
        "# Overhead  Shared Object  Symbol\n"
        "    80.00%  app              [.] work\n"
        "    20.00%  app              [.] main\n")
    (tmp / "app-symoff.txt").write_text(
        "# Overhead  Shared Object  Symbol  Symbol Offset\n"
        "    80.00%  app              [.] work  [.] work+0x4\n"
        "    20.00%  app              [.] main  [.] main\n")
    perf_exe = tmp / "perf-app"
    perf_exe.write_text("""#!/bin/sh
case "$1" in
  report)
    case "$*" in
      *symoff*) cat %s ;;
      *srcline*|*graph*) exit 1 ;;
      *) cat %s ;;
    esac
    exit 0 ;;
esac
exit 0
""" % (tmp / "app-symoff.txt", tmp / "app.txt"))
    perf_exe.chmod(0o755)
    fake_nm = tmp / "fake-nm"
    fake_nm.write_text("""#!/bin/sh
printf '0000000000001000 T work\\n'
printf '0000000000001100 T main\\n'
exit 0
""")
    fake_nm.chmod(0o755)
    fake_a2l = tmp / "fake-addr2line"
    fake_a2l.write_text("""#!/bin/sh
for a in "$@"; do
  case "$a" in
    0x*) printf '%s\\n' "$a"; printf 'work\\n/app.c:42\\n' ;;
  esac
done
exit 0
""")
    fake_a2l.chmod(0o755)
    out2 = tmp / "symbols-app.json"
    env = dict(os.environ)
    env["AURA_PERF_NM"] = str(fake_nm)
    env["AURA_PERF_ADDR2LINE"] = str(fake_a2l)
    r = subprocess.run([sys.executable, str(SYMBOLIZE), str(perf_exe), "data",
                        str(out2), "--exe", "/tmp/app"],
                       capture_output=True, text=True, timeout=60, env=env)
    appdoc = json.loads(out2.read_text()) if out2.is_file() else {}
    approws = {row["symbol"]: row for row in appdoc.get("rows", [])}
    work = approws.get("work") or {}
    check("executable row gets file:line via addr2line/nm", r.returncode == 0
          and work.get("file") == "/app.c" and work.get("line") == 42,
          json.dumps(work) + r.stderr[:300])
    check("executable row keeps the sampled address",
          work.get("addr") == "0x1004", json.dumps(work))
    check("unavailable srcline is recorded, not hidden",
          "srcline-unavailable" in (appdoc.get("unknowns") or [])
          and "no-debuginfo" not in (appdoc.get("unknowns") or []),
          json.dumps(appdoc.get("unknowns")))

    # 5. #66: stripped libc bare addresses keep DSO+offset and are named
    # unresolved; empty callers are recorded as unknown.
    (tmp / "libc.txt").write_text(
        "# Overhead  Shared Object  Symbol\n"
        "    60.00%  libc.so.6      [.] 0x143b00\n"
        "    40.00%  prog           [.] scan\n")
    perf_libc = tmp / "perf-libc"
    perf_libc.write_text("""#!/bin/sh
case "$1" in
  report)
    case "$*" in
      *srcline*|*graph*) exit 1 ;;
      *) cat %s ;;
    esac
    exit 0 ;;
esac
exit 0
""" % (tmp / "libc.txt"))
    perf_libc.chmod(0o755)
    out3 = tmp / "symbols-libc.json"
    # Pin the no-symbols case: the host libc may export a symbol whose
    # range happens to contain 0x143b00, which is the next case's subject.
    empty_nm = tmp / "fake-nm-empty"
    empty_nm.write_text("#!/bin/sh\nexit 0\n")
    empty_nm.chmod(0o755)
    empty_libc = tmp / "empty-libc.so.6"
    empty_libc.write_text("")
    env3 = dict(os.environ)
    env3.update({"AURA_PERF_NM": str(empty_nm), "AURA_PERF_LIBC": str(empty_libc)})
    r = subprocess.run([sys.executable, str(SYMBOLIZE), str(perf_libc), "data",
                        str(out3)], capture_output=True, text=True, timeout=60,
                       env=env3)
    libcdoc = json.loads(out3.read_text()) if out3.is_file() else {}
    libcrow = [row for row in libcdoc.get("rows", [])
               if "libc" in (row.get("dso") or "")]
    check("libc bare address becomes libc:unresolved",
          r.returncode == 0 and libcrow
          and libcrow[0].get("symbol") == "libc:unresolved",
          json.dumps(libcrow))
    check("libc row keeps dso and offset/addr",
          libcrow and libcrow[0].get("dso") == "libc.so.6"
          and libcrow[0].get("offset") == "0x143b00"
          and libcrow[0].get("addr") == "0x143b00",
          json.dumps(libcrow))
    check("libc-unresolved and callers-unavailable are unknowns",
          "libc-unresolved" in (libcdoc.get("unknowns") or [])
          and "callers-unavailable" in (libcdoc.get("unknowns") or []),
          json.dumps(libcdoc.get("unknowns")))

    # 6. #65: slow srcline/callgraph are bounded, not two 60s hangs.
    slow_perf = tmp / "perf-slow"
    slow_perf.write_text("""#!/bin/sh
case "$1" in
  report)
    case "$*" in
      *srcline*|*graph*) sleep 30 ;;
      *symoff*) cat %s ;;
      *) cat %s ;;
    esac
    exit 0 ;;
esac
exit 0
""" % (tmp / "app-symoff.txt", tmp / "app.txt"))
    slow_perf.chmod(0o755)
    out4 = tmp / "symbols-slow.json"
    env = dict(os.environ)
    env["AURA_PERF_SRCLINE_TIMEOUT"] = "0.4"
    env["AURA_PERF_CALLGRAPH_TIMEOUT"] = "0.4"
    t0 = time.time()
    r = subprocess.run([sys.executable, str(SYMBOLIZE), str(slow_perf), "data",
                        str(out4)], capture_output=True, text=True, timeout=15, env=env)
    elapsed = time.time() - t0
    slowdoc = json.loads(out4.read_text()) if out4.is_file() else {}
    check("slow srcline/callgraph time out quickly", r.returncode == 0
          and elapsed < 5, "elapsed=%.2s rc=%s" % (elapsed, r.returncode))
    check("timeouts are recorded in unknowns",
          "srcline-timeout" in (slowdoc.get("unknowns") or [])
          and "callers-timeout" in (slowdoc.get("unknowns") or []),
          json.dumps(slowdoc.get("unknowns")))
    check("rows survive the heavy timeouts", slowdoc.get("rows"),
          json.dumps(slowdoc)[:400])

    # 7. #65: --quick and large data skip the heavy passes entirely.
    t0 = time.time()
    out5 = tmp / "symbols-quick.json"
    r = subprocess.run([sys.executable, str(SYMBOLIZE), str(slow_perf), "data",
                        str(out5), "--quick"], capture_output=True, text=True,
                       timeout=15)
    elapsed = time.time() - t0
    quickdoc = json.loads(out5.read_text()) if out5.is_file() else {}
    check("--quick skips srcline and callgraph",
          r.returncode == 0 and elapsed < 5
          and "srcline-skipped" in (quickdoc.get("unknowns") or [])
          and "callers-skipped" in (quickdoc.get("unknowns") or []),
          "elapsed=%.2s %s" % (elapsed, json.dumps(quickdoc.get("unknowns"))))
    big = tmp / "big.data"
    with open(big, "wb") as fh:
        fh.truncate(17 * 1024 * 1024)
    out6 = tmp / "symbols-large.json"
    env_large = dict(os.environ)
    env_large["AURA_PERF_CALLGRAPH_TIMEOUT"] = "0.4"
    t0 = time.time()
    r = subprocess.run([sys.executable, str(SYMBOLIZE), str(slow_perf), str(big),
                        str(out6)], capture_output=True, text=True, timeout=15,
                       env=env_large)
    elapsed = time.time() - t0
    largedoc = json.loads(out6.read_text()) if out6.is_file() else {}
    check("large perf.data bounds caller expansion instead of skipping it",
          r.returncode == 0 and elapsed < 5
          and "srcline-skipped" in (largedoc.get("unknowns") or [])
          and "callers-timeout" in (largedoc.get("unknowns") or [])
          and (largedoc.get("skip_reasons") or {}).get("srcline") == "large-data",
          "elapsed=%.2s %s" % (elapsed, json.dumps(largedoc.get("unknowns"))))

    # 8. #68/#69: partial callers on timeout, thread/command attribution, and
    # bounded libc range resolution.
    partial_graph = """    74.47%  [.] work
            |
            --- main
                add (inlined)
                find
"""
    perf_big = tmp / "perf-big"
    perf_big.write_text("""#!/bin/sh
case "$1" in
  report)
    case "$*" in
      *comm,pid,dso,symbol*)
        cat <<'EOF2'
# Overhead  Command      Pid:Command        Shared Object  Symbol
    60.00%  aura-fiber   100:aura-fiber     libc.so.6      [.] 0x1004
    40.00%  aura         101:aura           prog           [.] work
EOF2
        exit 0 ;;
      *graph*)
        cat <<'EOF3'
__GRAPH__
EOF3
        sleep 30
        exit 0 ;;
      *symoff*) exit 1 ;;
      *) cat <<'EOF4'
# Overhead  Shared Object  Symbol
    60.00%  libc.so.6      [.] 0x1004
    40.00%  prog           [.] work
EOF4
        exit 0 ;;
    esac ;;
esac
exit 0
""".replace("__GRAPH__", partial_graph.rstrip()))
    perf_big.chmod(0o755)
    fake_nm = tmp / "fake-nm-thread"
    fake_nm.write_text("""#!/bin/sh
case " $* " in
  *" -D "*) printf '0000000000001000 0000000000000100 T fake_pthread_lock\\n' ;;
  *) printf '0000000000001000 T work\\n' ;;
esac
exit 0
""")
    fake_nm.chmod(0o755)
    fake_libc = tmp / "fake-libc.so.6"
    fake_libc.write_text("")
    out7 = tmp / "symbols-thread.json"
    env7 = dict(os.environ)
    env7.update({"AURA_PERF_NM": str(fake_nm), "AURA_PERF_LIBC": str(fake_libc),
                 "AURA_PERF_CALLGRAPH_TIMEOUT": "0.5"})
    r = subprocess.run([sys.executable, str(SYMBOLIZE), str(perf_big), str(big),
                        str(out7), "--callers-budget", "5"],
                       capture_output=True, text=True, timeout=15, env=env7)
    tdoc = json.loads(out7.read_text()) if out7.is_file() else {}
    trows = {row.get("symbol"): row for row in tdoc.get("rows", [])}
    check("timeout keeps partial callers and records callers-partial",
          r.returncode == 0 and "callers-partial" in (tdoc.get("unknowns") or [])
          and (trows.get("find") or {}).get("callers"),
          json.dumps(tdoc.get("unknowns")) + " " + json.dumps(trows.get("find")))
    check("profile rows carry command/thread attribution",
          (tdoc.get("by_command") or [])
          and any(x.get("command") == "aura-fiber" for x in tdoc.get("by_thread", []))
          and "commands" in (trows.get("fake_pthread_lock") or {}),
          json.dumps(tdoc.get("by_command")) + " " + json.dumps(tdoc.get("by_thread"))[:400])
    check("libc exported symbol range resolves offset",
          (trows.get("fake_pthread_lock") or {}).get("libc_resolution") == "symbol-range"
          and "libc-unresolved" not in (tdoc.get("unknowns") or []),
          json.dumps(trows.get("fake_pthread_lock")) + " " + json.dumps(tdoc.get("unknowns")))
    check("caller budget is recorded",
          tdoc.get("caller_budget") == 5, json.dumps(tdoc.get("caller_budget")))

    shutil_rmtree(tmp)
    return fail


def shutil_rmtree(path):
    import shutil
    shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
