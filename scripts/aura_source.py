#!/usr/bin/env python3
"""Aura source analysis for `aura-perf fix` (aura-perf#52).

Reads a target program's source and reports:
  - its top-level define forms and the top-level call forms
  - the entry call: the define a top-level form calls, with its argument
    expressions, so the generated spec can reproduce the run
  - a memoizing genome per define: the rule proposer's candidate family
    for an arbitrary Aura target. The checksum in the gate is what
    keeps a speculative memoization correct: an impure define fails the
    checksum and is rolled back.
"""
import re


def balanced_form(src, start):
    """The form text at src[start], or ""."""
    depth = 0
    i = start
    n = len(src)
    in_str = False
    while i < n:
        c = src[i]
        if in_str:
            if c == "\\":
                i += 2
                continue
            if c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == ";":
            while i < n and src[i] != "\n":
                i += 1
            continue
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return src[start:i + 1]
        i += 1
    return ""


def top_forms(src):
    """(kind, text) for each top-level form; kind is define or call."""
    out = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        if c == ";":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if c in " \t\r\n":
            i += 1
            continue
        if c == "(":
            text = balanced_form(src, i)
            if not text:
                i += 1
                continue
            kind = "define" if re.match(r"\(\s*define\s", text) else "call"
            out.append((kind, text))
            i += len(text)
            continue
        i += 1
    return out


def split_params(param_text):
    """The parameter names of "(f a b)" -> ["a", "b"]."""
    inner = param_text.strip()
    if inner.startswith("(") and inner.endswith(")"):
        inner = inner[1:-1]
    parts = [p.strip() for p in inner.split(" ") if p.strip()]
    return parts[1:] if parts else []


def define_name(form):
    """The name of a top-level define form, or ""."""
    m = re.match(r"\(\s*define\s+\(", form)
    if not m:
        m2 = re.match(r"\(\s*define\s+([^\s()]+)", form)
        return m2.group(1) if m2 else ""
    p = form.index("(", form.index("define"))
    plist = balanced_form(form, p)
    if not plist:
        return ""
    return plist.strip()[1:].split(" ")[0].strip("()")


def defines(src):
    """[{name, params, body, text, form}] for every top-level define."""
    out = []
    for kind, text in top_forms(src):
        if kind != "define":
            continue
        m = re.match(r"\(\s*define\s+\(", text)
        if not m:
            continue
        p = text.index("(", text.index("define"))
        plist = balanced_form(text, p)
        if not plist:
            continue
        name = plist.strip()[1:].split(" ")[0].strip("()")
        body = text[p + len(plist):-1].strip()
        out.append({"name": name, "params": split_params(plist), "body": body,
                    "text": text, "form": text})
    return out


def calls(src):
    """The top-level forms that are not defines."""
    return [t for kind, t in top_forms(src) if kind == "call"]


def split_args(text):
    """The argument expressions of a call, as text (balanced forms)."""
    out = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
            continue
        if c == "(":
            form = balanced_form(text, i)
            if not form:
                i += 1
                continue
            out.append(form)
            i += len(form)
            continue
        j = i
        while j < n and text[j] not in " \t\r\n()":
            j += 1
        out.append(text[i:j])
        i = j
    return out


def entry_call(src):
    """The define a top-level form calls, with its argument expressions.

    Looks for (display (f ...)), (println (f ...)), (print (f ...)) and
    the plain (f ...) form. Returns {name, args, arg} or None.
    """
    defs = {d["name"] for d in defines(src)}
    for text in calls(src):
        m = re.match(r"\(\s*(display|println|print)\s+\(", text)
        if m:
            p = text.index("(", m.end() - 1)
            inner = balanced_form(text, p)
        else:
            inner = text
        if not inner:
            continue
        nm = re.match(r"\(\s*([^\s()]+)", inner)
        if not nm:
            continue
        name = nm.group(1)
        if name not in defs:
            continue
        args_text = inner[len(nm.group(0)):inner.rfind(")")].strip()
        args = split_args(args_text)
        return {"name": name, "args": args, "arg": args[0] if args else ""}
    return None


def memo_genome(d):
    """A memoizing genome for one define.

    (define (f a b) BODY) becomes a closure over its own cache: the
    same arguments are computed once. The value is unchanged for a pure
    define; the gate's checksum refuses the rest.

    The cache is an association list, not a hash table: the genome is
    evaluated in the trial workspace, where std/hash may not be
    required, and a candidate must not depend on that.
    """
    if not d["params"]:
        return None
    ps = d["params"]
    args = " ".join(ps)
    body = d["body"]
    # A body with several forms becomes one (begin ...).
    forms = [t for _, t in top_forms(body)]
    if len(forms) > 1:
        body = "(begin " + " ".join(forms) + ")"
    elif not forms:
        return None
    else:
        body = forms[0]
    # The define keeps its procedure shape (a rebind of a procedure must
    # stay one) and consults the seed's shared cache.
    key = f"(list '{d['name']} {args})"
    hit = f"(let ((hit (perf-perf-cache-get {key})))"
    store = (f"(let ((v {body}))"
             f" (perf-perf-cache-put! {key} v)"
             f" v)")
    lookup = f"(if hit (cdr hit) {store})"
    return f"(define ({d['name']} {args}) {hit} {lookup}))"


def catalog_entries(defs, limit=6):
    """[{id, target, genome, expect, counter}] — the rule candidates."""
    out = []
    for d in defs[:limit]:
        g = memo_genome(d)
        if not g:
            continue
        out.append({"id": f"memoize-{d['name']}", "target": d["name"], "genome": g,
                    "thought": f"memoize {d['name']}: compute each argument set once",
                    "expect": "lower-task-clock", "counter": "task-clock"})
    return out


# ── the transformed seed ──────────────────────────────────────────────
# The runtime measures a kernel: a define it can call, and an oracle:
# the value that kernel produced at baseline. A target program's
# observable behavior is what it PRINTS, so the transformation routes
# every (display X) into a captured value instead of stdout, and adds a
# kernel define that runs the program's own entry call and returns that
# captured value. The target's defines stay untouched, so they stay
# rebindable, and the checksum is the program's own output.

CAPTURE = "perf-perf-value"
KERNEL = "perf-perf-kernel"

PRELUDE = f"""(define {CAPTURE} #f)
(define (perf-perf-value-set! v) (set! {CAPTURE} v) v)
(define perf-perf-cache '())
(define (perf-perf-cache-get k)
  (let loop ((c perf-perf-cache))
    (if (null? c) #f
        (if (equal? (car (car c)) k) (car c) (loop (cdr c))))))
(define (perf-perf-cache-put! k v)
  (set! perf-perf-cache (cons (cons k v) perf-perf-cache))
  v)
"""


def _display_forms(src):
    """Every (display EXPR) form in the source, at any depth.

    The form's text and the expression it displays. The expression is
    the value the program makes observable.
    """
    out = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        if c == ";":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if c == '"':
            i += 1
            while i < n and src[i] != '"':
                i += 2 if src[i] == "\\" else 1
            i += 1
            continue
        if c == "(":
            form = balanced_form(src, i)
            if not form:
                i += 1
                continue
            m = re.match(r"\(\s*(display|print)\s+(.+)\)\s*$", form, re.S)
            if m:
                out.append((form, m.group(2).strip()))
                i += len(form)
                continue
            i += 1
            continue
        i += 1
    return out


SETTER = "perf-perf-value-set!"


def _fresh_param(src, base="perf-perf-input"):
    """A kernel parameter name not used anywhere in the target source.

    The kernel embeds the target's top-level call, which may reference a
    top-level define (xs, n, ...). A fixed parameter name shadows it and
    silently feeds the kernel an empty placeholder instead of the target's
    data.
    """
    name = base
    i = 0
    while name in src:
        i += 1
        name = f"{base}-{i}"
    return name


def transform(src):
    """The seed source for the runtime.

    Returns {seed, kernel, entry_call, defines} or None when the program
    does not display a value (nothing to be the oracle).
    """
    displays = _display_forms(src)
    if not displays:
        return None
    entry = entry_call(src)
    if not entry:
        return None
    # Replace each (display X) with (perf-perf-value-set! X).
    body = src
    for text, expr in displays:
        body = body.replace(text, f"({SETTER} {expr})")
    # The seed keeps the requires and the defines; the top-level call
    # that produces the observable value becomes the kernel's body. It is
    # the display/print form we just rewrote, not whatever call happens
    # to be last in the file (e.g. (newline)).
    forms = [t for kind, t in top_forms(body)
             if kind == "define" or t.lstrip().startswith("(require")]
    call_forms = [t for kind, t in top_forms(body) if kind == "call"]
    producing = [t for t in call_forms if SETTER in t]
    call_text = producing[-1] if producing else (call_forms[-1] if call_forms else "")
    if not call_text:
        return None
    param = _fresh_param(body)
    kernel_form = (f"(define ({KERNEL} {param})\n"
                   f"  (begin {call_text}\n"
                   f"         {CAPTURE}))")
    seed = PRELUDE + "\n".join(forms) + "\n" + kernel_form + "\n"
    return {"seed": seed, "kernel": KERNEL, "entry_call": call_text,
            "entry_name": entry["name"], "defines": defines(body)}
