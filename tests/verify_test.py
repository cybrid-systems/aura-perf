#!/usr/bin/env python3
"""aura-perf verify (aura-perf#55): the gate itself.

A tiny project with a known slow spot, a patch that speeds it up while
keeping the output identical, one that changes the output, one that
does not compile, and one that makes the program slower. The project
directory must come back byte-identical.

No root, no network, no perf, no Aura binary.
"""
import difflib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERIFY = ROOT / "scripts" / "verify.py"

# ── the C project under test ─────────────────────────────────────────
# The slow spot does the same work ten times over. The fast patch does
# it once and multiplies: same output, ten times less work. A margin
# this wide cannot be flipped by machine noise.
C_SLOW = """\
#include <stdio.h>

static volatile long guard = 0;

/* The slow spot: the same work is done ten times over. */
static long work(long n)
{
    long total = 0;
    for (long i = 1; i <= n; i++) {
        total += (i * 2654435761L) % 1000003L;
        if (i % 1000 == 0)
            guard = total;
    }
    return total;
}

int main(void)
{
    long n = 30000000;
    long total = 0;
    int k;
    for (k = 0; k < 10; k++)
        total += work(n);
    printf("%ld\\n", total);
    return 0;
}
"""

# same output, one tenth of the work
C_FAST = C_SLOW.replace(
    """    long total = 0;
    int k;
    for (k = 0; k < 10; k++)
        total += work(n);
    printf("%ld\\n", total);""",
    """    long one = work(n);
    printf("%ld\\n", one * 10);""")

# same output, twice the work
C_SLOWER = C_SLOW.replace(
    """    long total = 0;
    int k;
    for (k = 0; k < 10; k++)
        total += work(n);
    printf("%ld\\n", total);""",
    """    long total = 0;
    long extra = 0;
    int k;
    for (k = 0; k < 10; k++)
        total += work(n);
    for (k = 0; k < 10; k++)
        extra += work(n);
    guard = extra;
    printf("%ld\\n", total);""")

# different output
C_CHANGED = C_SLOW.replace('printf("%ld\\n", total);',
                           'printf("%ld\\n", total + 1);')

# does not compile
C_BROKEN = C_SLOW.replace("    return total;", "    return total;;; )")

# ── the shell project under test (no compiler needed) ───────────────
SH_SLOW = """\
#!/bin/sh
total=0
i=1
while [ "$i" -le 120000 ]; do
    total=$((total + i))
    i=$((i + 1))
done
echo "$total"
"""

SH_FAST = """\
#!/bin/sh
echo "7200060000"
"""

# same output, twice the work
SH_SLOWER = """\
#!/bin/sh
total=0
i=1
while [ "$i" -le 120000 ]; do
    total=$((total + i))
    i=$((i + 1))
done
j=1
while [ "$j" -le 120000 ]; do
    j=$((j + 1))
done
echo "$total"
"""

SH_CHANGED = """\
#!/bin/sh
echo "7200060001"
"""

SH_BROKEN = """\
#!/bin/sh
if [ ; then
fi
"""


def compiler():
    for name in ("gcc", "cc", "clang"):
        path = shutil.which(name)
        if path:
            return name, path
    return None, None


def project_files(use_c):
    """(file name, source, build command, run command, variants)."""
    if use_c:
        return ("slow.c", C_SLOW, "gcc -O2 -g slow.c -o slow", "./slow",
                {"fast": C_FAST, "slower": C_SLOWER, "changed": C_CHANGED,
                 "broken": C_BROKEN})
    return ("slow.sh", SH_SLOW, "cp slow.sh prog.sh && chmod +x prog.sh",
            "./prog.sh",
            {"fast": SH_FAST, "slower": SH_SLOWER, "changed": SH_CHANGED,
             "broken": SH_BROKEN})


def make_patch(path, name, old, new):
    """A git-style unified diff: patch -p1 finds the file."""
    diff = difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                fromfile="a/" + name, tofile="b/" + name)
    Path(path).write_text("".join(diff))
    return path


def tree_hash(root):
    """A recursive hash of every file: path, size and content."""
    h = hashlib.sha256()
    root = Path(root)
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        h.update(rel.encode())
        if p.is_symlink():
            h.update(b"L" + os.readlink(p).encode())
        elif p.is_dir():
            h.update(b"D")
        else:
            h.update(b"F")
            h.update(str(p.stat().st_size).encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def run_verify(project, patch, build, cmd, extra=None):
    args = [sys.executable, str(VERIFY), "--patch", str(patch),
            "--build", build, "--cmd", cmd, "--dir", str(project), "--json"]
    if extra:
        args += extra
    return subprocess.run(args, capture_output=True, text=True, timeout=300)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="aura-perf-verify-test-"))
    fail = 0

    def check(name, ok, detail=""):
        nonlocal fail
        if ok:
            print("ok %s" % name)
        else:
            fail += 1
            print("FAIL %s" % name)
            if detail:
                print("     %s" % detail.replace("\n", "\n     ")[:1200])

    cname, _ = compiler()
    use_c = cname is not None
    name, slow, build_cmd, run_cmd, variants = project_files(use_c)
    print("verify_test: %s" % ("using %s" % cname if use_c else "using /bin/sh"))

    project = tmp / "project"
    project.mkdir()
    (project / name).write_text(slow)
    if not use_c:
        (project / name).chmod(0o755)
    patches = tmp / "patches"
    patches.mkdir()

    good = make_patch(patches / "good.diff", name, slow, variants["fast"])
    bad = make_patch(patches / "bad.diff", name, slow, variants["changed"])
    slower = make_patch(patches / "slower.diff", name, slow, variants["slower"])
    broken_patch = make_patch(patches / "broken.diff", name, slow, variants["broken"])

    before = tree_hash(project)

    # 1. a patch that speeds the program up and keeps the output: KEEP
    r = run_verify(project, good, build_cmd, run_cmd)
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    check("good patch is KEEP (exit 0)", r.returncode == 0
          and doc.get("decision") == "KEEP" and doc.get("ok") is True
          and doc.get("constraints_ok") is True,
          "rc=%s out=%s err=%s" % (r.returncode, r.stdout[:600], r.stderr[:400]))
    check("good patch reports a speedup", (doc.get("speedup_x") or 0) > 1.0
          and doc.get("baseline", {}).get("output_hash")
          == doc.get("candidate", {}).get("output_hash"),
          json.dumps(doc)[:600])
    check("good patch envelope is complete",
          doc.get("kind") == "verified-hypothesis" and doc.get("schema_version") == 1
          and "aura" in doc and "environment" in doc and "artifacts" in doc,
          json.dumps(doc)[:600])
    check("good patch reports the workdir artifact",
          bool(doc.get("artifacts", {}).get("workdir")),
          json.dumps(doc)[:600])

    # 2. a patch that changes the output: ROLLBACK, output-changed
    r = run_verify(project, bad, build_cmd, run_cmd)
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    check("output-changing patch is ROLLBACK (exit 4)", r.returncode == 4
          and doc.get("decision") == "ROLLBACK" and doc.get("reason") == "output-changed"
          and doc.get("constraints_ok") is False,
          "rc=%s out=%s err=%s" % (r.returncode, r.stdout[:600], r.stderr[:400]))

    # 3. a patch that makes the program slower: ROLLBACK, slower
    r = run_verify(project, slower, build_cmd, run_cmd)
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    check("slowing patch is ROLLBACK (exit 4)", r.returncode == 4
          and doc.get("decision") == "ROLLBACK" and doc.get("reason") in ("slower", "not-faster"),
          "rc=%s out=%s err=%s" % (r.returncode, r.stdout[:600], r.stderr[:400]))

    # 4. a patch that does not compile: exit 3, build-failed
    r = run_verify(project, broken_patch, build_cmd, run_cmd)
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    check("broken patch is exit 3 build-failed", r.returncode == 3
          and doc.get("exit_reason") == "build-failed" and doc.get("ok") is False,
          "rc=%s out=%s err=%s" % (r.returncode, r.stdout[:600], r.stderr[:400]))
    check("build failure names the fix", "fix" in doc, json.dumps(doc)[:600])

    # 5. a patch that does not apply: exit 3, patch-failed
    junk = patches / "junk.diff"
    junk.write_text("--- a/nothing.c\n+++ b/nothing.c\n@@ -1 +1 @@\n-x\n+y\n")
    r = run_verify(project, junk, build_cmd, run_cmd)
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    check("unapplicable patch is exit 3 patch-failed", r.returncode == 3
          and doc.get("exit_reason") == "patch-failed",
          "rc=%s out=%s err=%s" % (r.returncode, r.stdout[:600], r.stderr[:400]))

    # 6. usage error: exit 2
    r = subprocess.run([sys.executable, str(VERIFY), "--patch", str(good),
                        "--cmd", run_cmd, "--dir", str(project), "--json"],
                       capture_output=True, text=True, timeout=60)
    check("missing --build is exit 2", r.returncode == 2, "rc=%s %s" % (r.returncode, r.stderr[:300]))

    # 7. a target that never finishes: exit 3, the timeout is named
    hang = tmp / "hang.sh"
    hang.write_text("#!/bin/sh\nsleep 30\n")
    hang.chmod(0o755)
    hang_project = tmp / "hang-project"
    hang_project.mkdir()
    (hang_project / "prog.sh").write_text("#!/bin/sh\nsleep 30\n")
    (hang_project / "prog.sh").chmod(0o755)
    hang_patch = tmp / "hang.diff"
    hang_patch.write_text("--- a/prog.sh\n+++ b/prog.sh\n@@ -1 +1 @@\n-#!/bin/sh\n+#!/bin/sh\n")
    r = subprocess.run([sys.executable, str(VERIFY), "--patch", str(hang_patch),
                        "--build", "cp prog.sh prog2.sh",
                        "--cmd", "./prog2.sh", "--dir", str(hang_project),
                        "--timeout", "2", "--json"],
                       capture_output=True, text=True, timeout=120)
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    check("a target that hangs is exit 3 with a fix", r.returncode == 3
          and doc.get("exit_reason") in ("timeout", "cmd-failed")
          and "fix" in doc,
          "rc=%s out=%s err=%s" % (r.returncode, r.stdout[:600], r.stderr[:400]))

    # 8. the temp copy is gone and the project is untouched
    r = run_verify(project, good, build_cmd, run_cmd)
    try:
        workdir = json.loads(r.stdout).get("artifacts", {}).get("workdir")
    except Exception:
        workdir = None
    check("the temp copy is removed", bool(workdir) and not Path(workdir).exists(),
          "workdir=%s" % workdir)

    after = tree_hash(project)
    check("the original directory is byte-identical", before == after,
          "before=%s after=%s" % (before, after))
    check("the original directory has no new files",
          sorted(p.name for p in project.iterdir()) == [name],
          str(sorted(p.name for p in project.iterdir())))

    # 8. the human output (no --json) says the verdict
    r = subprocess.run([sys.executable, str(VERIFY), "--patch", str(good),
                        "--build", build_cmd, "--cmd", run_cmd,
                        "--dir", str(project)],
                       capture_output=True, text=True, timeout=300)
    check("human output names the verdict", r.returncode == 0
          and "KEEP" in r.stdout and "speedup" in r.stdout,
          "rc=%s out=%s err=%s" % (r.returncode, r.stdout[:400], r.stderr[:300]))

    shutil.rmtree(tmp, ignore_errors=True)
    return fail


if __name__ == "__main__":
    sys.exit(main())
