#!/usr/bin/env python3
"""aura-perf diff / query (aura-perf#53): compare two call-context-tree
documents, and ask questions of one of them.

  python3 scripts/cct_diff.py diff A.json B.json [--json]
  python3 scripts/cct_diff.py query FILE.json --hot N | --subtree NODE \
      | --callers SYM | --class C [--json]

Documents this reads are the ones aura-perf already writes:
  out/profile.json     kind=native-profile     "top" rows
  out/diagnosis.json   kind=diagnosis          "evidence"."top" rows
  out/evidence.json    kind=autotune-evidence  "cct" / "baseline-cct"

All three become one node list: {id, cost, class, file, line, callers,
stack}. A perf CCT node costs its task-clock; a profile row costs its
overhead percentage. An evidence document has two trees; the candidate
tree ("cct") is the one that answers, and "baseline-cct" is the
fallback when a document carries only that.

Every --json stdout is one envelope (aura-perf#46).
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from aura_perf_json import envelope


class UsageError(Exception):
    """A usage problem: exit 2, message on stderr."""


class Unavailable(Exception):
    """A file we cannot read: exit 3, with the fix."""

    def __init__(self, message, path):
        super().__init__(message)
        self.path = path


# ── numbers ────────────────────────────────────────────────────────────

def num(value):
    """A numeric cost; anything else counts as zero."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return value
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0


def tidy(value):
    """Round a float so deltas do not carry binary noise."""
    if isinstance(value, float):
        return round(value, 6)
    return value


def strings(value):
    """A list of strings, whatever the document put there."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [v for v in value if isinstance(v, str)]
    return []


# ── the unified node list ──────────────────────────────────────────────

def frames_above(stack, *names):
    """The frames of a stack that are not the node's own frame.

    A stack runs from the outermost frame to the node itself, so the
    node's own name is its last entry. Recursion repeats the name, so
    only the deepest occurrence is the node itself.
    """
    frames = list(stack)
    for name in names:
        if name and name in frames:
            frames.pop(len(frames) - 1 - frames[::-1].index(name))
            break
    return frames


def cct_nodes(cct, doc_class):
    """One node per entry of a perf-cct "nodes" list."""
    out = []
    for entry in cct.get("nodes") or []:
        if not isinstance(entry, dict):
            continue
        nid = entry.get("id") or entry.get("define") or ""
        stack = strings(entry.get("stack"))
        if not stack:
            parent = entry.get("parent") or ""
            stack = ([parent, nid] if parent else ([nid] if nid else []))
        cost = entry.get("task-clock")
        if cost is None:
            cost = entry.get("exclusive-ms")
        if cost is None:
            cost = entry.get("inclusive-ms")
        if cost is None:
            cost = 0
        out.append({"id": nid, "cost": num(cost), "class": doc_class or "",
                    "file": None, "line": None,
                    "parent": entry.get("parent") or "",
                    "callers": frames_above(stack, nid, entry.get("define") or ""),
                    "stack": stack})
    return out


def row_nodes(rows, bottleneck):
    """One node per profile/diagnosis "top" row."""
    bottleneck = bottleneck or {}
    hot_symbol = bottleneck.get("symbol") or ""
    hot_short = bottleneck.get("symbol_short") or ""
    hot_class = bottleneck.get("class") or ""
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = row.get("symbol") or "?"
        callers = strings(row.get("callers"))
        stack = callers + [symbol]
        is_hot = (hot_symbol and symbol == hot_symbol) or \
                 (hot_short and row.get("symbol_short") == hot_short)
        cls = hot_class if (hot_class and is_hot) else ""
        out.append({"id": symbol, "cost": num(row.get("overhead_pct")),
                    "class": cls, "file": row.get("file"), "line": row.get("line"),
                    "parent": "",
                    "callers": callers, "stack": stack})
    return out


def build_nodes(doc):
    """Turn any aura-perf document into the unified node list.

    Returns the nodes and the kind of list they came from: a CCT is
    not ranked, a profile "top" list is.
    """
    if not isinstance(doc, dict):
        raise UsageError("document is not a JSON object")
    doc_class = doc.get("class") or ""
    cct = doc.get("cct")
    if isinstance(cct, dict):
        return cct_nodes(cct, doc_class), "cct"
    if doc.get("kind") == "perf-cct" and isinstance(doc.get("nodes"), list):
        return cct_nodes(doc, doc_class), "cct"
    base = doc.get("baseline-cct")
    if isinstance(base, dict):
        return cct_nodes(base, doc_class), "cct"
    if isinstance(doc.get("top"), list):
        return row_nodes(doc["top"], doc.get("bottleneck")), "rows"
    # The symbolizer's own document (out/symbols.json): the same row
    # shape, under "rows".
    if isinstance(doc.get("rows"), list):
        return row_nodes(doc["rows"], doc.get("bottleneck")), "rows"
    evidence = doc.get("evidence")
    if isinstance(evidence, dict) and isinstance(evidence.get("top"), list):
        return row_nodes(evidence["top"], doc.get("bottleneck")), "rows"
    if isinstance(doc.get("bottleneck"), dict):
        return row_nodes([], doc.get("bottleneck")), "rows"
    raise UsageError("no CCT nodes in this document "
                     "(expected \"cct\", \"baseline-cct\" or \"top\")")


def load_document(path):
    """Read one JSON document, or fail with a usage error."""
    p = Path(path)
    if not p.exists():
        raise UsageError("no such file: %s" % path)
    if not p.is_file():
        raise UsageError("not a file: %s" % path)
    try:
        text = p.read_text(encoding="utf-8")
    except PermissionError:
        raise Unavailable("cannot read %s: permission denied" % path, path)
    except OSError as e:
        raise UsageError("cannot read %s: %s" % (path, e))
    try:
        return json.loads(text)
    except ValueError as e:
        raise UsageError("cannot parse %s as JSON: %s" % (path, e))


# ── diff ───────────────────────────────────────────────────────────────

def hot_node(nodes):
    """The node with the highest cost; ties keep document order."""
    best = None
    for node in nodes:
        if best is None or node["cost"] > best["cost"]:
            best = node
    return best


def doc_class(doc):
    """The class a document knows about, if any."""
    cls = doc.get("class") or ""
    if cls:
        return cls
    bottleneck = doc.get("bottleneck")
    if isinstance(bottleneck, dict):
        return bottleneck.get("class") or ""
    return ""


def costs_of(nodes):
    """id -> its cost; a symbol seen twice keeps its hottest occurrence."""
    out = {}
    for node in nodes:
        nid = node["id"]
        if nid not in out or num(node["cost"]) > num(out[nid]):
            out[nid] = node["cost"]
    return out


def diff_documents(doc_a, doc_b, path_a, path_b):
    """The cct-diff envelope: node deltas plus the hot node per side."""
    nodes_a, _ = build_nodes(doc_a)
    nodes_b, _ = build_nodes(doc_b)
    cost_a = costs_of(nodes_a)
    cost_b = costs_of(nodes_b)
    rows = []
    for nid in set(cost_a) | set(cost_b):
        before = cost_a.get(nid, 0)
        after = cost_b.get(nid, 0)
        rows.append({"id": nid, "before": tidy(before), "after": tidy(after),
                     "delta": tidy(num(after) - num(before)),
                     "removed": nid in cost_a and nid not in cost_b,
                     "added": nid in cost_b and nid not in cost_a})
    rows.sort(key=lambda r: (-abs(num(r["delta"])), r["id"]))
    hot_a = hot_node(nodes_a)
    hot_b = hot_node(nodes_b)
    class_before = (hot_a["class"] if hot_a else "") or doc_class(doc_a)
    class_after = (hot_b["class"] if hot_b else "") or doc_class(doc_b)
    environment = doc_a.get("environment") or doc_b.get("environment") or {}
    # The total time each run took, when the document carries it: the
    # node shares say where the time went, the total says how much.
    total_a = num(doc_a.get("wall_ms")) if doc_a.get("wall_ms") is not None else None
    total_b = num(doc_b.get("wall_ms")) if doc_b.get("wall_ms") is not None else None
    doc = envelope("cct-diff", ok=True, exit_reason="ok",
                   artifacts={"before": path_a, "after": path_b},
                   environment=environment,
                   nodes=rows,
                   hot_before=hot_a["id"] if hot_a else None,
                   hot_after=hot_b["id"] if hot_b else None,
                   class_before=class_before or None,
                   class_after=class_after or None,
                   total_ms_before=total_a,
                   total_ms_after=total_b,
                   total_ms_delta=(tidy(total_b - total_a)
                                   if total_a is not None and total_b is not None
                                   else None))
    return doc


# ── query ──────────────────────────────────────────────────────────────

def ancestors(nodes):
    """id -> the ids above it, following the parent links."""
    parent = {n["id"]: (n.get("parent") or "") for n in nodes}
    up = {}
    for nid in parent:
        seen = []
        cur = parent.get(nid) or ""
        while cur and cur not in seen:
            seen.append(cur)
            cur = parent.get(cur) or ""
        up[nid] = seen
    return up


def query_nodes(nodes, kind, mode, value):
    """The nodes one query selects."""
    if mode == "hot":
        if kind == "cct":
            # A CCT is not ranked: the hottest node is the costliest one.
            ordered = sorted(range(len(nodes)),
                             key=lambda i: (-num(nodes[i]["cost"]), i))
        else:
            # A profile "top" list is already ranked by cost.
            ordered = list(range(len(nodes)))
        return [nodes[i] for i in ordered[:value]]
    if mode == "subtree":
        up = ancestors(nodes)
        return [n for n in nodes
                if n["id"] == value or value in n["stack"] or value in up.get(n["id"], ())]
    if mode == "callers":
        return [n for n in nodes if n["id"] == value]
    if mode == "class":
        wanted = value.lower()
        return [n for n in nodes if (n["class"] or "").lower() == wanted]
    raise UsageError("unknown query mode: %s" % mode)


def query_document(doc, path, mode, value):
    """The cct-query envelope: the selected nodes."""
    nodes, kind = build_nodes(doc)
    selected = query_nodes(nodes, kind, mode, value)
    rows = [{"id": n["id"], "cost": tidy(n["cost"]), "class": n["class"],
             "file": n["file"], "line": n["line"], "callers": n["callers"],
             "stack": n["stack"]} for n in selected]
    doc_out = envelope("cct-query", ok=True, exit_reason="ok",
                       artifacts={"data": path},
                       environment=doc.get("environment") or {},
                       query={"mode": mode, "value": value},
                       nodes=rows, count=len(rows))
    return doc_out


# ── text output ────────────────────────────────────────────────────────

def print_diff(doc):
    print("diff %s -> %s" % (doc["artifacts"]["before"], doc["artifacts"]["after"]))
    for row in doc["nodes"]:
        if row["added"]:
            state = "added"
        elif row["removed"]:
            state = "removed"
        else:
            state = "same" if not num(row["delta"]) else "changed"
        print("  %-40s before=%s after=%s delta=%s %s"
              % (row["id"], row["before"], row["after"], row["delta"], state))
    print("hot_before=%s hot_after=%s" % (doc["hot_before"], doc["hot_after"]))


def print_query(doc):
    q = doc["query"]
    print("query %s %s: %d node(s)" % (q["mode"], q["value"], doc["count"]))
    for row in doc["nodes"]:
        print("  %-40s cost=%s class=%s %s:%s"
              % (row["id"], row["cost"], row["class"] or "-",
                 row["file"] or "-", row["line"] if row["line"] is not None else "-"))
        if row["callers"]:
            print("      callers: %s" % " <- ".join(row["callers"]))


# ── cli ────────────────────────────────────────────────────────────────

class Parser(argparse.ArgumentParser):
    """argparse exits 2 on a bad flag; we want to say so in our own way."""

    def error(self, message):
        raise UsageError(message)


def normalize(argv):
    """Give --hot its default count when the flag carries no number.

    `--hot` alone means the default count; a number after it is the
    count. Anything else after it is left for argparse to complain
    about.
    """
    out = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        out.append(arg)
        if arg == "--hot":
            nxt = argv[i + 1] if i + 1 < len(argv) else ""
            if not nxt or nxt.startswith("--"):
                out.append("5")
        i += 1
    return out


def parse_args(argv):
    parser = Parser(prog="cct_diff.py", add_help=True,
                    description="compare or query aura-perf CCT documents")
    subs = parser.add_subparsers(dest="verb", parser_class=Parser)
    diff = subs.add_parser("diff", help="compare two documents")
    diff.add_argument("before")
    diff.add_argument("after")
    diff.add_argument("--json", action="store_true")
    query = subs.add_parser("query", help="query one document")
    query.add_argument("file")
    query.add_argument("--hot", type=int, metavar="N")
    query.add_argument("--subtree", metavar="NODE")
    query.add_argument("--callers", metavar="SYM")
    query.add_argument("--class", dest="klass", metavar="C")
    query.add_argument("--json", action="store_true")
    return parser.parse_args(normalize(argv))


def select_query(args):
    """Exactly one selector, or a usage error."""
    chosen = [(name, value) for name, value in
              (("hot", args.hot), ("subtree", args.subtree),
               ("callers", args.callers), ("class", args.klass))
              if value is not None]
    if not chosen:
        raise UsageError("query needs one of --hot, --subtree, --callers, --class")
    if len(chosen) > 1:
        raise UsageError("query takes one selector, got %s"
                         % ", ".join("--" + name for name, _ in chosen))
    mode, value = chosen[0]
    if mode == "hot":
        if value < 0:
            raise UsageError("--hot needs a count, not %s" % value)
    return mode, value


def fail(message, as_json, kind):
    """A usage error: exit 2, one clear line on stderr."""
    print("cct_diff: %s" % message, file=sys.stderr)
    if as_json:
        doc = envelope(kind, ok=False, exit_reason="usage",
                       environment={}, error=message)
        print(json.dumps(doc, indent=2, ensure_ascii=False))
    raise SystemExit(2)


def unavailable(err, as_json, kind):
    """An unreadable file: exit 3, with the fix that opens it up."""
    message = str(err)
    print("cct_diff: %s" % message, file=sys.stderr)
    if as_json:
        doc = envelope(kind, ok=False, exit_reason="unavailable",
                       environment={}, error=message,
                       fix="chmod a+r %s" % err.path)
        print(json.dumps(doc, indent=2, ensure_ascii=False))
    raise SystemExit(3)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    kind = "cct-diff" if argv[:1] == ["diff"] else "cct-query"
    try:
        args = parse_args(argv)
        if args.verb == "diff":
            doc_a = load_document(args.before)
            doc_b = load_document(args.after)
            doc = diff_documents(doc_a, doc_b, args.before, args.after)
            if args.json:
                print(json.dumps(doc, indent=2, ensure_ascii=False))
            else:
                print_diff(doc)
            return 0
        if args.verb == "query":
            mode, value = select_query(args)
            source = load_document(args.file)
            doc = query_document(source, args.file, mode, value)
            if args.json:
                print(json.dumps(doc, indent=2, ensure_ascii=False))
            else:
                print_query(doc)
            return 0
        raise UsageError("unknown verb: %s" % (args.verb or "(none)"))
    except UsageError as e:
        fail(str(e), as_json, kind)
    except Unavailable as e:
        unavailable(e, as_json, kind)
    return 2


if __name__ == "__main__":
    sys.exit(main())
