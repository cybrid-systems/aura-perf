#!/usr/bin/env python3
"""Symbolize a perf.data into rows with dso, symbol, addr, file:line,
inline chain and callers (aura-perf#48). Never invents a source line:
no DWARF -> file/line null and unknowns says no-debuginfo.

  python3 scripts/symbolize.py PERF_BIN DATA OUT_JSON [--exe PATH]

Rows come from `perf report --sort dso,symbol,srcline`. Callers and
inline frames come from the call-graph report when the machine allows
one; without a call-graph, the inline chain of the hot address and PLT
entries are the evidence (strcmp@plt <- find <- add). libc without
symbols stays unresolved with a hint, never a fabricated name.
"""
import json
import re
import subprocess
import sys
from pathlib import Path


def run(cmd, timeout=60):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout
    except Exception:
        return 1, ""


def num(value):
    """A number; anything else counts as zero."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return value
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0


def _parse_report(out):
    rows = []
    for line in out.splitlines():
        m = re.match(r"\s*([0-9.]+)%\s+(.*)$", line)
        if not m:
            continue
        pct = float(m.group(1))
        parts = re.split(r"\s{2,}", m.group(2).strip())
        dso = parts[0] if parts else ""
        sym = re.sub(r"^\[[^\]]+\]\s*", "", parts[1] if len(parts) > 1 else "").strip()
        src = parts[2] if len(parts) > 2 else ""
        rows.append({"overhead_pct": pct, "dso": dso, "symbol": sym,
                     "source": src or None})
    return rows


def report_rows(perf, data):
    """The rows, one per symbol.

    The symbol view is the lossless one: perf's srcline sort splits a
    symbol into one row per source line AND drops the samples it cannot
    place on a line (measured: 15% of the overhead on a C++ binary).
    So the rows come from the symbol sort, and the source lines are a
    lookup on top (srcline_lines).
    """
    for sort in ("dso,symbol", "symbol"):
        rc, out = run([perf, "report", "--stdio", "-i", data, "-g", "none",
                       "--no-children", "--sort", sort, "--percent-limit", "0.05"])
        if rc == 0 and out.strip():
            rows = _parse_report(out)
            if rows:
                return rows, sort
    return [], None


def srcline_lines(perf, data):
    """symbol -> the source line perf attributes to it (best effort)."""
    rc, out = run([perf, "report", "--stdio", "-i", data, "-g", "none",
                   "--no-children", "--sort", "dso,symbol,srcline",
                   "--percent-limit", "0.3"])
    lines = {}
    if rc != 0:
        return lines
    for r in _parse_report(out):
        src = r.get("source") or ""
        m = re.match(r"^(.*?):(\d+)$", src)
        if not m or int(m.group(2)) <= 0:
            continue
        key = (r["dso"], r["symbol"])
        if key not in lines:
            lines[key] = (m.group(1), int(m.group(2)))
    return lines


def callers_of(perf, data):
    """symbol -> {chain: [(name, inlined)]} from the call-graph report.

    The graph prints the frames of one sample from the outer function
    down to the function the sample is really in. The LAST frame is
    the sampled one: for a sample inside an inlined find(), the chain
    is main -> add (inlined) -> find (inlined), and find is what ran.
    perf's own symbol column names the outer frame (main), so the leaf
    is the symbol that belongs in the row.
    """
    rc, out = run([perf, "report", "--stdio", "-i", data, "--no-children",
                   "--sort", "symbol", "--percent-limit", "0.5",
                   "-g", "graph,0.3,caller"])
    if rc != 0:
        return {}
    res = {}
    cur = None
    for line in out.splitlines():
        m = re.match(r"\s*([0-9.]+)%\s+\[[^\]]+\]\s+(\S+)", line)
        if m:
            cur = m.group(2)
            res.setdefault(cur, {"chain": []})
            continue
        if cur is None:
            continue
        fm = re.match(r"\s+(?:---|[|\\ ]+--?[0-9.]+%--)(\S+)(.*)$", line)
        if not fm:
            fm = re.match(r"\s{10,}(\S+)(.*)$", line)
        if fm:
            name, rest = fm.group(1), fm.group(2)
            if name.startswith("0x") or name.startswith("|") or name.startswith("---"):
                continue
            chain = res[cur]["chain"]
            if not chain or chain[-1][0] != name:
                chain.append((name, "(inlined)" in rest))
    return res


def addr2line_chain(exe, addr):
    rc, out = run(["addr2line", "-i", "-f", "-C", "-e", exe, addr])
    if rc != 0:
        return []
    ls = out.splitlines()
    chain = []
    for i in range(0, len(ls) - 1, 2):
        fn, loc = ls[i], ls[i + 1]
        if loc and not loc.startswith("??:"):
            f, _, ln = loc.rpartition(":")
            chain.append({"function": fn, "file": f,
                          "line": int(ln) if ln.isdigit() else None})
    return chain


def main():
    perf, data, dest = sys.argv[1:4]
    exe = None
    if "--exe" in sys.argv:
        exe = sys.argv[sys.argv.index("--exe") + 1]
    rows, sort = report_rows(perf, data)
    callers = callers_of(perf, data)
    srclines = srcline_lines(perf, data)
    unknowns = []

    hexre = re.compile(r"^0x[0-9a-f]+$")
    libc_seen = False
    for r in rows:
        sym = r["symbol"] or ""
        r["addr"] = sym if hexre.match(sym) else None
        r["file"] = None
        r["line"] = None
        r["inlined_into"] = []
        r["callers"] = []
        # The source line perf attributes to this symbol (best effort:
        # the srcline view only sees the samples it can place on a line).
        hit = srclines.get((r.get("dso") or "", sym))
        if hit:
            r["file"], r["line"] = hit
        if r["addr"] and exe:
            chain = addr2line_chain(exe, r["addr"])
            if chain:
                # addr2line prints the frames outermost first; the last
                # one is the function the address really is in, and its
                # file:line is the source of the sample.
                leaf = chain[-1]
                r["file"] = leaf["file"]
                r["line"] = leaf["line"]
                r["symbol"] = leaf["function"]
                r["inlined_into"] = [c["function"] for c in chain[:-1]]
            else:
                unknowns.append("no-debuginfo")
        cg = callers.get(sym) or callers.get(r["symbol"]) or {}
        chain = cg.get("chain", [])
        # The leaf of the graph chain is the function the sample ran in.
        # When it differs from perf's symbol column (an inlined body),
        # the leaf is the symbol and the frames above it are its
        # callers.
        leaf = chain[-1][0] if chain else ""
        if leaf and leaf != r["symbol"]:
            r["symbol"] = leaf
        above = chain[:-1] if chain and chain[-1][0] == leaf else chain
        graph_callers = [n for n, inlined in above if not inlined]
        graph_inlined = [n for n, inlined in above if inlined]
        for n in graph_callers:
            if n not in r["callers"]:
                r["callers"].append(n)
        for n in graph_inlined:
            if n not in r["inlined_into"]:
                r["inlined_into"].append(n)
        r["symbol_short"] = r["symbol"].split("(")[0]
        # A row in the target's own binary, named but without a source
        # line, means the binary carries no debug info. A PLT stub or a
        # libc row has no source of its own and is not missing one.
        if (r["file"] is None and r["line"] is None
                and "libc" not in (r["dso"] or "")
                and r["dso"] and not r["dso"].startswith("[")
                and "@plt" not in (r["symbol"] or "")
                and not (r["symbol"] or "").startswith("0x")):
            if "no-debuginfo" not in unknowns:
                unknowns.append("no-debuginfo")
        if "libc" in (r["dso"] or "") and (r["addr"] or not r["symbol"]):
            libc_seen = True
            r["symbol"] = r["symbol"] or "libc:unresolved"
    if libc_seen:
        unknowns.append("libc-unresolved")

    plt = [r["symbol"].split("@")[0] for r in rows if "@plt" in (r["symbol"] or "")]

    # One row per symbol. perf's srcline sort splits a C++ symbol into
    # one row per source line, which makes "the hottest function" look
    # like a dozen 2% rows and hides where the time actually is.
    merged = {}
    order = []
    for r in rows:
        key = (r.get("dso") or "", r.get("symbol") or "")
        if key not in merged:
            merged[key] = r
            order.append(key)
            continue
        m = merged[key]
        m["overhead_pct"] = round(num(m.get("overhead_pct")) + num(r.get("overhead_pct")), 4)
        if m.get("file") is None and r.get("file") is not None:
            m["file"], m["line"] = r.get("file"), r.get("line")
        for n in (r.get("callers") or []):
            if n not in (m.get("callers") or []):
                m.setdefault("callers", []).append(n)
        for n in (r.get("inlined_into") or []):
            if n not in (m.get("inlined_into") or []):
                m.setdefault("inlined_into", []).append(n)
    rows = [merged[k] for k in order]
    rows.sort(key=lambda r: -num(r.get("overhead_pct")))

    doc = {"rows": rows, "sort": sort, "unknowns": sorted(set(unknowns)),
           "plt_calls": plt, "exe": exe}
    Path(dest).write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    print(dest)


if __name__ == "__main__":
    main()
