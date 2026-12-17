#!/usr/bin/env python3
"""Symbolize a perf.data into rows with dso, symbol, addr, file:line,
inline chain and callers (aura-perf#48, #65, #66). Never invents a source
line: no DWARF -> file/line null and unknowns says no-debuginfo.

  python3 scripts/symbolize.py PERF_BIN DATA OUT_JSON [--exe PATH]
         [--quick] [--no-callgraph] [--no-srcline]

Rows come from the fast `perf report --sort dso,symbol` view. Source
lines for the target executable come from its symbol table (`nm`) and
`addr2line`/`llvm-symbolizer`, not only from perf's `srcline` sort: on
large recordings perf's srcline and call-graph reports can take minutes.
Those two expansions are best effort and bounded by their own timeouts
(AURA_PERF_SRCLINE_TIMEOUT / AURA_PERF_CALLGRAPH_TIMEOUT, default 8s
each), skipped for very large data or --quick, and whatever was not
available is recorded in unknowns (srcline-timeout, srcline-skipped,
callers-timeout, callers-skipped, callers-unavailable, ...).

A stripped libc row keeps its DSO and offset (dso=libc.so.6,
addr/offset=0x...) and is named libc:unresolved, never a bare address
pretending to be a symbol. Callers and inline frames come from the
call-graph report when it is available; without one, the inline chain
of the hot address and PLT entries are the evidence.
"""
import json
import os
import re
import select
import shutil
import subprocess
import sys
import time
from pathlib import Path


def _env_float(name, default):
    try:
        v = float(os.environ.get(name, ""))
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


def _env_int(name, default):
    try:
        v = int(os.environ.get(name, ""))
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


BASE_TIMEOUT = _env_float("AURA_PERF_REPORT_TIMEOUT", 6.0)
THREAD_TIMEOUT = _env_float("AURA_PERF_THREAD_TIMEOUT", BASE_TIMEOUT)
SRCLINE_TIMEOUT = _env_float("AURA_PERF_SRCLINE_TIMEOUT", 8.0)
CALLGRAPH_TIMEOUT = _env_float("AURA_PERF_CALLGRAPH_TIMEOUT", 8.0)
ADDR2LINE_TIMEOUT = _env_float("AURA_PERF_ADDR2LINE_TIMEOUT", 10.0)
LARGE_DATA_BYTES = _env_int("AURA_PERF_LARGE_DATA_BYTES", 16 * 1024 * 1024)
HEX_RE = re.compile(r"^0x[0-9a-fA-F]+$")


def run(cmd, timeout=60):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout
    except subprocess.TimeoutExpired:
        return 124, ""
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


def _strip_decor(s):
    """Remove perf's `[.]`/`[k]`/`[i]` column decorator."""
    return re.sub(r"^\[[^\]]+\]\s*", "", (s or "").strip()).strip()


def _parse_report(out):
    rows = []
    for line in out.splitlines():
        m = re.match(r"\s*([0-9.]+)%\s+(.*)$", line)
        if not m:
            continue
        pct = float(m.group(1))
        parts = [p.strip() for p in re.split(r"\s{2,}", m.group(2).strip()) if p.strip()]
        dso = parts[0] if parts else ""
        sym = _strip_decor(parts[1] if len(parts) > 1 else "")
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
    lookup on top (srcline_lines / the target's symbol table).
    """
    for sort in ("dso,symbol", "symbol"):
        rc, out = run([perf, "report", "--stdio", "-i", data, "-g", "none",
                       "--no-children", "--sort", sort, "--percent-limit", "0.05"],
                      timeout=BASE_TIMEOUT)
        if rc == 0 and out.strip():
            rows = _parse_report(out)
            if rows:
                return rows, sort
        if rc == 124:
            # Do not spend a second base timeout after the first hung.
            break
    return [], None


def symoff_rows(perf, data):
    """(dso, symbol) -> offset inside the symbol, best effort.

    `--sort dso,symbol,symoff` is as fast as the symbol sort (it does
    not need DWARF source lines) and turns an nm symbol address into the
    exact sampled instruction address for addr2line.
    """
    rc, out = run([perf, "report", "--stdio", "-i", data, "-g", "none",
                   "--no-children", "--sort", "dso,symbol,symoff",
                   "--percent-limit", "0.05"], timeout=BASE_TIMEOUT)
    res = {}
    if rc != 0:
        return res
    for line in out.splitlines():
        m = re.match(r"\s*([0-9.]+)%\s+(.*)$", line)
        if not m:
            continue
        parts = [p.strip() for p in re.split(r"\s{2,}", m.group(2).strip()) if p.strip()]
        if len(parts) < 3:
            continue
        dso = parts[0]
        sym = _strip_decor(parts[1])
        offraw = _strip_decor(parts[2])
        om = re.search(r"\+0x([0-9a-fA-F]+)$", offraw) or \
            re.search(r"\+([0-9]+)$", offraw)
        if not om:
            continue
        try:
            off = int(om.group(1), 16 if "0x" in om.group(0) else 10)
        except ValueError:
            continue
        res.setdefault((dso, sym), off)
    return res


def srcline_lines(perf, data):
    """(symbol -> source line, status). Status: ok | timeout | unavailable."""
    rc, out = run([perf, "report", "--stdio", "-i", data, "-g", "none",
                   "--no-children", "--sort", "dso,symbol,srcline",
                   "--percent-limit", "0.3"], timeout=SRCLINE_TIMEOUT)
    lines = {}
    if rc == 124:
        return lines, "timeout"
    if rc != 0:
        return lines, "unavailable"
    for r in _parse_report(out):
        src = r.get("source") or ""
        m = re.match(r"^(.*?):(\d+)$", src)
        if not m or int(m.group(2)) <= 0:
            continue
        key = (r["dso"], r["symbol"])
        if key not in lines:
            lines[key] = (m.group(1), int(m.group(2)))
    if not lines:
        return lines, "unavailable"
    return lines, "ok"


def _run_stream(cmd, timeout, max_lines=20000):
    """Collect at most max_lines stdout lines until timeout; never hangs."""
    wrapped = cmd
    if shutil.which("stdbuf"):
        wrapped = ["stdbuf", "-oL"] + cmd
    try:
        p = subprocess.Popen(wrapped, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, bufsize=0)
    except Exception:
        return [], False, 1, False
    lines = []
    pending = b""
    timed_out = False
    truncated = False
    start = time.monotonic()
    fd = p.stdout.fileno()
    try:
        while len(lines) < max_lines:
            rem = timeout - (time.monotonic() - start)
            if rem <= 0:
                timed_out = True
                break
            try:
                ready, _, _ = select.select([fd], [], [], min(rem, 0.25))
            except Exception:
                timed_out = True
                break
            if not ready:
                if p.poll() is not None:
                    break
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            pending += chunk
            while b"\n" in pending and len(lines) < max_lines:
                raw, pending = pending.split(b"\n", 1)
                lines.append(raw.decode("utf-8", "replace") + "\n")
        else:
            truncated = True
        if pending and len(lines) < max_lines:
            lines.append(pending.decode("utf-8", "replace"))
    finally:
        if p.poll() is None:
            try:
                p.kill()
            except Exception:
                pass
        try:
            p.wait(timeout=1)
        except Exception:
            pass
    return lines, timed_out or truncated, (p.returncode if p.returncode is not None else 1), truncated


def _parse_callers(lines, candidates=None):
    res = {}
    cur = None
    for line in lines:
        m = re.match(r"\s*([0-9.]+)%\s+\[[^\]]+\]\s+(\S+)", line)
        if m:
            sym = m.group(2)
            cur = sym if (not candidates or sym in candidates) else None
            if cur is not None:
                res.setdefault(cur, {"chain": []})
            continue
        if cur is None:
            continue
        fm = re.match(r"\s+(?:---\s*|[|\\ ]+--?[0-9.]+%--)\s*(\S+)(.*)$", line)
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


def callers_of(perf, data, candidates=None, max_lines=20000):
    """(symbol -> {chain: [(name, inlined)]}, status).

    The graph prints the frames of one sample from the outer function
    down to the function the sample is really in. The LAST frame is
    the sampled one: for a sample inside an inlined find(), the chain
    is main -> add (inlined) -> find (inlined), and find is what ran.
    perf's own symbol column names the outer frame (main), so the leaf
    is the symbol that belongs in the row.
    """
    cmd = [perf, "report", "--stdio", "-i", data, "--no-children",
           "--sort", "symbol", "--percent-limit", "0.5",
           "-g", "graph,0.3,caller"]
    lines, interrupted, rc, _truncated = _run_stream(cmd, CALLGRAPH_TIMEOUT, max_lines)
    res = _parse_callers(lines, candidates)
    has_yes = any(v.get("chain") for v in res.values())
    if interrupted:
        if has_yes:
            return res, "partial"
        return {}, "timeout"
    if rc != 0 and not has_yes:
        return {}, "unavailable"
    if not has_yes:
        return {}, "unavailable"
    return res, "ok"


def thread_rows(perf, data):
    """Return (rows with command/pid, status) for #69."""
    rc, out = run([perf, "report", "--stdio", "-i", data, "-g", "none",
                   "--no-children", "--sort", "comm,pid,dso,symbol",
                   "--percent-limit", "0.05"], timeout=THREAD_TIMEOUT)
    if rc == 124:
        return [], "timeout"
    if rc != 0 or not out.strip():
        return [], "unavailable"
    header = None
    for line in out.splitlines():
        if line.startswith("# Overhead") and "Command" in line:
            header = line
            break
    if not header:
        return [], "unavailable"
    rows = []
    for line in out.splitlines():
        m = re.match(r"\s*([0-9.]+)%\s+(.*)$", line)
        if not m:
            continue
        parts = [p.strip() for p in re.split(r"\s{2,}", m.group(2).strip()) if p.strip()]
        if len(parts) >= 4 and "Pid:Command" in header:
            comm, pid, dso, sym = parts[0], parts[1], parts[2], _strip_decor(parts[3])
        elif len(parts) >= 3:
            comm, pid, dso, sym = parts[0], None, parts[1], _strip_decor(parts[2])
        else:
            continue
        rows.append({"overhead_pct": float(m.group(1)), "command": comm,
                     "pid": pid, "dso": dso, "symbol": sym})
    if not rows:
        return [], "unavailable"
    return rows, "ok"


def _libc_path(dso):
    if not dso:
        return None
    override = os.environ.get("AURA_PERF_LIBC")
    candidates = [override] if override else []
    if os.path.isabs(dso):
        candidates.append(dso)
    name = os.path.basename(dso)
    for d in ("/lib/aarch64-linux-gnu", "/usr/lib/aarch64-linux-gnu",
              "/lib/x86_64-linux-gnu", "/usr/lib/x86_64-linux-gnu",
              "/lib64", "/lib", "/usr/lib"):
        candidates.append(os.path.join(d, name))
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return None


def libc_symbols(libc):
    """Export-symbol ranges from nm -D -S; empty when unavailable."""
    nm = _tool("AURA_PERF_NM", ["nm"])
    if not nm or not libc:
        return []
    rc, out = run([nm, "-D", "-S", "--defined-only", libc], timeout=BASE_TIMEOUT)
    if rc != 0:
        return []
    syms = []
    for line in out.splitlines():
        p = line.split()
        if len(p) < 4 or not re.match(r"^[0-9a-fA-F]+$", p[0]):
            continue
        try:
            addr = int(p[0], 16)
            size = int(p[1], 16)
        except ValueError:
            continue
        if size <= 0:
            continue
        name = p[3].split("@", 1)[0]
        syms.append((addr, size, name))
    syms.sort()
    return syms


def libc_annotate(row, syms):
    """Attach exact offset/range candidate for a stripped libc row."""
    raw = row.get("offset") or row.get("addr") or row.get("symbol")
    if not raw or not HEX_RE.match(str(raw)):
        return
    off = int(str(raw), 16)
    row["libc_offset"] = "0x%x" % off
    if not syms:
        row["libc_resolution"] = "unresolved"
        return
    exact = None
    nearest = None
    for addr, size, name in syms:
        if addr <= off < addr + size:
            exact = (addr, size, name)
            break
        if addr <= off and (nearest is None or addr > nearest[0]):
            nearest = (addr, size, name)
    if exact:
        row["libc_candidate"] = exact[2]
        row["libc_candidate_delta"] = "0x%x" % (off - exact[0])
        row["libc_resolution"] = "symbol-range"
        row["symbol"] = exact[2]
        row.pop("libc", None)
    elif nearest:
        row["libc_candidate"] = nearest[2]
        row["libc_candidate_delta"] = "0x%x" % (off - nearest[0])
        row["libc_resolution"] = "nearest-exported"
    else:
        row["libc_resolution"] = "unresolved"


def _tool(env_name, names):
    override = os.environ.get(env_name)
    if override:
        if os.path.isabs(override):
            return override if os.path.isfile(override) and os.access(override, os.X_OK) else None
        return shutil.which(override)
    for name in names:
        p = shutil.which(name)
        if p:
            return p
    return None


def _nm_map(exe):
    """symbol name -> symbol address (demangled), from the executable."""
    nm = _tool("AURA_PERF_NM", ["nm"])
    if not nm or not exe:
        return {}
    for args in (["-n", "-C", "--defined-only", exe], ["-n", "-C", exe]):
        rc, out = run([nm] + args, timeout=BASE_TIMEOUT)
        if rc == 0 and out.strip():
            break
    else:
        return {}
    exact = {}
    short = {}
    short_collision = set()
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3 or not re.match(r"^[0-9a-fA-F]+$", parts[0]):
            continue
        try:
            addr = int(parts[0], 16)
        except ValueError:
            continue
        name = parts[2].strip()
        if not name:
            continue
        exact.setdefault(name, addr)
        base = name.split("(", 1)[0].strip()
        if base:
            if base in short and short[base] != addr:
                short_collision.add(base)
            else:
                short.setdefault(base, addr)
    for k in short_collision:
        short.pop(k, None)
    # A perf symbol may carry a signature the nm demangler spells slightly
    # differently; the unique bare-function fallback catches that.
    merged = dict(short)
    merged.update(exact)
    return merged


def _parse_loc(loc):
    loc = (loc or "").strip()
    if not loc or loc.startswith("??:") or loc in ("??:0", "??:?"):
        return None
    m = re.match(r"^(.*):(\d+)(?:\s+\(discriminator\s+\d+\))?$", loc)
    if not m:
        return None
    line = int(m.group(2))
    if line <= 0:
        return None
    return m.group(1), line


def _addr2line_batch(exe, addrs):
    """address -> [frames outermost..leaf] through GNU addr2line."""
    tool = _tool("AURA_PERF_ADDR2LINE", ["addr2line"])
    if not tool or not addrs:
        return None
    uniq = sorted(set(addrs))
    rc, out = run([tool, "-a", "-i", "-f", "-C", "-e", exe] + uniq,
                  timeout=ADDR2LINE_TIMEOUT)
    if rc != 0:
        return {}
    res = {}
    cur = None
    fn = None
    for raw in out.splitlines():
        line = raw.rstrip("\r")
        if re.match(r"^0x[0-9a-fA-F]+$", line.strip()):
            try:
                cur = "0x%x" % int(line.strip(), 16)
            except ValueError:
                cur = line.strip().lower()
            res.setdefault(cur, [])
            fn = None
            continue
        if cur is None:
            continue
        if fn is None:
            fn = line.strip()
            continue
        loc = _parse_loc(line.strip())
        if loc:
            res[cur].append({"function": fn or "??",
                             "file": loc[0], "line": loc[1]})
        fn = None
    return res


def _llvm_symbolizer_batch(exe, addrs):
    """address -> frames through llvm-symbolizer (fallback)."""
    tool = _tool("AURA_PERF_LLVM_SYMBOLIZER", ["llvm-symbolizer"])
    if not tool or not addrs:
        return None
    uniq = sorted(set(addrs))
    rc, out = run([tool, "--obj=" + exe, "--inlines", "--demangle"] + uniq,
                  timeout=ADDR2LINE_TIMEOUT)
    if rc != 0:
        return {}
    blocks = [b for b in re.split(r"\n\s*\n", out.strip()) if b.strip()]
    res = {}
    if len(blocks) != len(uniq):
        return {}
    for addr, block in zip(uniq, blocks):
        ls = block.splitlines()
        frames = []
        for i in range(0, len(ls) - 1, 2):
            fn = ls[i].strip()
            loc_line = ls[i + 1].strip()
            loc = _parse_loc(loc_line.split(":", 2)[0] + ":" + loc_line.split(":", 2)[1]
                             if loc_line.count(":") >= 2 else loc_line)
            if loc:
                frames.append({"function": fn or "??",
                               "file": loc[0], "line": loc[1]})
        res[addr] = frames
    return res


def symbolize_addresses(exe, addrs):
    """address -> frames, trying addr2line first, then llvm-symbolizer."""
    if not exe or not addrs:
        return {}
    res = _addr2line_batch(exe, addrs)
    if res is not None:
        if res or not _tool("AURA_PERF_LLVM_SYMBOLIZER", ["llvm-symbolizer"]):
            return res
    llvm = _llvm_symbolizer_batch(exe, addrs)
    return llvm if llvm is not None else (res or {})


def addr2line_chain(exe, addr):
    res = _addr2line_batch(exe, [addr])
    if not res:
        return []
    return res.get("0x%x" % int(addr, 16), [])


def _dso_is_exe(dso, exe):
    if not exe or not dso:
        return False
    if dso.startswith("["):
        return False
    base = os.path.basename(exe)
    if dso == exe or dso == base or os.path.basename(dso) == base:
        return True
    try:
        return os.path.realpath(dso) == os.path.realpath(exe)
    except Exception:
        return False


def main():
    argv = sys.argv[1:]
    if len(argv) < 3:
        print("usage: symbolize.py PERF_BIN DATA OUT_JSON [--exe PATH] "
              "[--quick] [--no-callgraph] [--no-srcline]", file=sys.stderr)
        return 2
    perf, data, dest = argv[0], argv[1], argv[2]
    exe = None
    quick = False
    no_callgraph = False
    no_srcline = False
    caller_budget = _env_int("AURA_PERF_CALLERS_BUDGET", 10)
    i = 3
    while i < len(argv):
        a = argv[i]
        if a == "--exe" and i + 1 < len(argv):
            exe = argv[i + 1]
            i += 2
        elif a == "--quick":
            quick = True
            i += 1
        elif a == "--no-callgraph":
            no_callgraph = True
            i += 1
        elif a == "--no-srcline":
            no_srcline = True
            i += 1
        elif a == "--callers-budget" and i + 1 < len(argv):
            try:
                caller_budget = max(1, int(argv[i + 1]))
            except ValueError:
                caller_budget = 10
            i += 2
        else:
            i += 1

    try:
        data_bytes = os.path.getsize(data)
    except OSError:
        data_bytes = 0
    large = data_bytes > LARGE_DATA_BYTES

    rows, sort = report_rows(perf, data)
    unknowns = []
    skip_reasons = {}
    if sort is None:
        unknowns.append("report-unavailable")

    th_rows, th_status = thread_rows(perf, data)
    if th_status == "timeout":
        unknowns.append("threads-timeout")
        skip_reasons["threads"] = "timeout"
    elif th_status != "ok":
        unknowns.append("threads-unavailable")
        skip_reasons["threads"] = "unavailable"

    nm_map = {}
    if rows and exe:
        nm_map = _nm_map(exe)

    # The fast symbol-offset view is skipped in quick mode / on large data
    # so the minimal profile is written quickly; nm's symbol address still
    # yields a non-empty file:line for the executable's own symbols.
    symoff = {}
    if rows and exe and not quick and not large:
        symoff = symoff_rows(perf, data)

    skip_heavy = quick or large
    srclines = {}
    if quick or no_srcline or large:
        unknowns.append("srcline-skipped")
        if quick:
            skip_reasons["srcline"] = "quick"
        elif large:
            skip_reasons["srcline"] = "large-data"
        else:
            skip_reasons["srcline"] = "no-srcline"
    else:
        srclines, src_status = srcline_lines(perf, data)
        if src_status == "timeout":
            unknowns.append("srcline-timeout")
            skip_reasons["srcline"] = "timeout"
        elif src_status == "unavailable":
            unknowns.append("srcline-unavailable")
            skip_reasons["srcline"] = "unavailable"

    callers = {}
    if quick or no_callgraph:
        unknowns.append("callers-skipped")
        skip_reasons["callers"] = "quick" if quick else "no-callgraph"
    else:
        candidates = None
        if large:
            candidates = set()
            for r in rows:
                sym = (r.get("symbol") or "").strip()
                if sym and not HEX_RE.match(sym):
                    candidates.add(sym)
                if len(candidates) >= caller_budget:
                    break
        callers, cg_status = callers_of(perf, data, candidates=candidates if large else None)
        if cg_status == "partial":
            unknowns.append("callers-partial")
            skip_reasons["callers"] = "large-data-partial"
        elif cg_status == "timeout":
            unknowns.append("callers-timeout")
            skip_reasons["callers"] = "timeout"
        elif cg_status == "unavailable":
            unknowns.append("callers-unavailable")
            skip_reasons["callers"] = "unavailable"

    # Resolve the executable's own rows through nm + addr2line first (the
    # sample address comes from the symoff column when available, else the
    # symbol's base address).
    exe_addrs = {}
    for r in rows:
        sym = (r.get("symbol") or "").strip()
        r["addr"] = sym if HEX_RE.match(sym) else None
        r["offset"] = r["addr"]
        r["file"] = None
        r["line"] = None
        r["inlined_into"] = []
        r["callers"] = []
        r["_orig"] = sym
        if exe and _dso_is_exe(r.get("dso"), exe):
            addr = None
            if r["addr"]:
                addr = r["addr"]
            else:
                base = nm_map.get(sym)
                if base is None:
                    base = nm_map.get(sym.split("(", 1)[0].strip())
                if base is not None:
                    off = symoff.get((r.get("dso") or "", sym), 0)
                    addr = "0x%x" % (base + off)
                    r["addr"] = addr
            if addr:
                exe_addrs[r["_orig"]] = addr
                exe_addrs[(r.get("dso") or "", r["_orig"])] = addr

    chains = {}
    if exe_addrs:
        unique = sorted(set(exe_addrs.values()))
        chains = symbolize_addresses(exe, unique)

    hexre = HEX_RE
    thread_map = {}
    for tr in th_rows:
        thread_map.setdefault((tr.get("dso") or "", tr.get("symbol") or ""), []).append(tr)
    libc_syms_cache = {}
    libc_seen = False
    for r in rows:
        orig = r.pop("_orig", r.get("symbol") or "")
        sym = orig
        dso = r.get("dso") or ""
        # The source line perf attributes to this symbol (best effort:
        # the srcline view only sees the samples it can place on a line).
        hit = srclines.get((dso, orig))
        if hit:
            r["file"], r["line"] = hit

        # addr2line is the primary path for the target executable: it
        # works even when perf's srcline sort is unavailable or skipped.
        addr = r.get("addr")
        if exe and addr and _dso_is_exe(dso, exe):
            norm = "0x%x" % int(addr, 16) if HEX_RE.match(addr) else addr
            chain = chains.get(norm) or chains.get(addr) or []
            if chain:
                leaf = chain[-1]
                r["file"] = leaf["file"]
                r["line"] = leaf["line"]
                r["symbol"] = leaf["function"]
                r["inlined_into"] = [c["function"] for c in chain[:-1]]
            elif not hit:
                if "no-debuginfo" not in unknowns:
                    unknowns.append("no-debuginfo")

        tkey = (dso, orig)
        tlist = thread_map.get(tkey) or thread_map.get((dso, r.get("symbol") or "")) or []
        if tlist:
            tlist = sorted(tlist, key=lambda x: -num(x.get("overhead_pct")))
            r["commands"] = [{"command": x.get("command"), "pid": x.get("pid"),
                              "overhead_pct": x.get("overhead_pct")} for x in tlist[:8]]
            if len({x.get("command") for x in tlist}) == 1:
                r["command"] = tlist[0].get("command")
                if tlist[0].get("pid"):
                    r["pid"] = tlist[0].get("pid")
        cg = callers.get(orig) or callers.get(r["symbol"]) or {}
        chain = cg.get("chain", [])
        # The leaf of the graph chain is the function the sample ran in.
        # When it differs from perf's symbol column (an inlined body),
        # the leaf is the symbol and the frames above it are its callers.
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

        # A bare address is not a symbol. For a stripped libc row keep the
        # DSO and offset and name it libc:unresolved; other stripped DSOs
        # get their own <dso>:unresolved label, never a normal symbol.
        if hexre.match(sym):
            r["libc"] = "libc" in dso
            if "libc" in dso:
                r["symbol"] = "libc:unresolved"
                libc_seen = True
                libc_path = _libc_path(dso)
                if libc_path:
                    if libc_path not in libc_syms_cache:
                        libc_syms_cache[libc_path] = libc_symbols(libc_path)
                    libc_annotate(r, libc_syms_cache[libc_path])
            else:
                label = (dso.strip("[]") or "unknown")
                r["symbol"] = label + ":unresolved"
                if "dso-unresolved" not in unknowns:
                    unknowns.append("dso-unresolved")
            if not r.get("offset"):
                r["offset"] = addr or sym
        elif "libc" in dso and not sym:
            r["symbol"] = "libc:unresolved"
            r["libc"] = True
            libc_seen = True

        r["symbol_short"] = r["symbol"].split("(")[0]
        # A row in the target's own binary, named but without a source
        # line, means the binary carries no debug info. A PLT stub or a
        # libc row has no source of its own and is not missing one.
        if (r["file"] is None and r["line"] is None
                and "libc" not in dso
                and dso and not dso.startswith("[")
                and "@plt" not in (r["symbol"] or "")
                and not (r["symbol"] or "").endswith(":unresolved")
                and not (r["symbol"] or "").startswith("0x")):
            if "no-debuginfo" not in unknowns:
                unknowns.append("no-debuginfo")
        if "libc" in dso and r.get("symbol") == "libc:unresolved" and hexre.match(orig or ""):
            libc_seen = True
    unresolved_libc = [r for r in rows if "libc" in (r.get("dso") or "")
                       and (r.get("symbol") or "").endswith(":unresolved")]
    if unresolved_libc:
        unknowns.append("libc-unresolved")
    by_command = {}
    for tr in th_rows:
        c = tr.get("command") or "?"
        by_command[c] = by_command.get(c, 0.0) + num(tr.get("overhead_pct"))
    by_command = [{"command": c, "overhead_pct": round(v, 4)}
                  for c, v in sorted(by_command.items(), key=lambda kv: -kv[1])]
    libc_unresolved = [{"dso": r.get("dso"), "offset": r.get("offset"),
                        "overhead_pct": r.get("overhead_pct"),
                        "candidate": r.get("libc_candidate"),
                        "candidate_delta": r.get("libc_candidate_delta"),
                        "resolution": r.get("libc_resolution", "unresolved")}
                       for r in unresolved_libc]

    any_callers = any(r.get("callers") for r in rows)
    if callers and not any_callers and "callers-skipped" not in unknowns \
            and "callers-timeout" not in unknowns and "callers-unavailable" not in unknowns:
        unknowns.append("callers-unavailable")

    plt = [r["symbol"].split("@")[0] for r in rows if "@plt" in (r.get("symbol") or "")]

    # One row per symbol. perf's srcline sort splits a C++ symbol into
    # one row per source line, which makes "the hottest function" look
    # like a dozen 2% rows and hides where the time actually is.
    merged = {}
    order = []
    for r in rows:
        key = (r.get("dso") or "", r.get("symbol") or "")
        if key not in merged:
            r.pop("libc", None)
            merged[key] = r
            order.append(key)
            continue
        m = merged[key]
        m["overhead_pct"] = round(num(m.get("overhead_pct")) + num(r.get("overhead_pct")), 4)
        if m.get("file") is None and r.get("file") is not None:
            m["file"], m["line"] = r.get("file"), r.get("line")
        if m.get("addr") is None and r.get("addr") is not None:
            m["addr"] = r.get("addr")
        if m.get("offset") is None and r.get("offset") is not None:
            m["offset"] = r.get("offset")
        for n in (r.get("callers") or []):
            if n not in (m.get("callers") or []):
                m.setdefault("callers", []).append(n)
        for n in (r.get("inlined_into") or []):
            if n not in (m.get("inlined_into") or []):
                m.setdefault("inlined_into", []).append(n)
    rows = [merged[k] for k in order]
    rows.sort(key=lambda r: -num(r.get("overhead_pct")))

    doc = {"rows": rows, "sort": sort, "unknowns": sorted(set(unknowns)),
           "skip_reasons": skip_reasons, "caller_budget": caller_budget,
           "by_thread": th_rows[:200], "by_command": by_command,
           "libc_unresolved": libc_unresolved[:50],
           "plt_calls": plt, "exe": exe}
    tmp = Path(str(dest) + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, dest)
    print(dest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
