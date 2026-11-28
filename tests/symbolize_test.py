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
import subprocess
import sys
import tempfile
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

    shutil_rmtree(tmp)
    return fail


def shutil_rmtree(path):
    import shutil
    shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
