#!/usr/bin/env python3
"""aura-perf#41: S1's own target, gated by verify.

The M4 exit criterion is "S1 的 agent 补丁经 verify 门控得到 KEEP，错误补丁
ROLLBACK". S1 is the C strcmp scan (tests/scenarios/s1/slow.c). This
test applies two patches to it: the hash-table rewrite an agent would
write (same output, much less work) and a wrong one (same speed, wrong
output). The first must be KEEP, the second ROLLBACK, and the original
directory must be untouched.
"""
import difflib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERIFY = ROOT / "scripts" / "verify.py"
S1_BUILD = ROOT / "tests" / "scenarios" / "s1" / "build.sh"

# The fast rewrite: the same table of keys, but the lookup goes through
# a hash instead of a linear strcmp scan. Same output (the number of
# distinct keys), a fraction of the work.
FAST = """#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define N 20000
#define B 65536
typedef struct { char key[24]; int cnt; } Ent;
static Ent tab[N]; static int nent;
static int slots[B];
static unsigned hashk(const char *k){ unsigned h=2166136261u; while(*k){ h^=(unsigned char)*k++; h*=16777619u; } return h; }
static void add(const char*k){ unsigned h=hashk(k)&(B-1);
  for(;;){ int i=slots[h];
    if(i==0){ i=nent+1; slots[h]=i; strcpy(tab[i].key,k); tab[i].cnt=1; nent++; return; }
    if(strcmp(tab[i].key,k)==0){ tab[i].cnt++; return; }
    h=(h+1)&(B-1); } }
int main(void){
  char buf[24]; unsigned s=12345;
  for(int r=0;r<400000;r++){ s=s*1103515245u+12345u; snprintf(buf,sizeof buf,"key%u",(s>>8)%15000); add(buf);}
  printf("%d\\n",nent); return 0; }
"""

# The wrong rewrite: the same shape and the same speed, but it prints
# one more than the table holds.
WRONG = FAST.replace('printf("%d\\n",nent);', 'printf("%d\\n",nent+1);')


def compiler():
    for name in ("gcc", "cc", "clang"):
        path = shutil.which(name)
        if path:
            return name, path
    return None, None


def make_patch(path, old, new):
    diff = difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                fromfile="a/slow.c", tofile="b/slow.c")
    Path(path).write_text("".join(diff))
    return path


def tree_hash(root):
    import hashlib
    h = hashlib.sha256()
    root = Path(root)
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        h.update(rel.encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def run_verify(project, patch, build_cmd, run_cmd):
    return subprocess.run(
        [sys.executable, str(VERIFY), "--patch", str(patch),
         "--build", build_cmd, "--cmd", run_cmd, "--dir", str(project), "--json"],
        capture_output=True, text=True, timeout=300)


def main():
    cname, _ = compiler()
    if not cname:
        print("skip verify_s1_test: no C compiler")
        return 0
    if not S1_BUILD.is_file():
        print("skip verify_s1_test: %s is missing" % S1_BUILD)
        return 0

    tmp = Path(tempfile.mkdtemp(prefix="aura-perf-verify-s1-"))
    # S1's target is generated, not checked in: the scenario's own build
    # script produces it, exactly as the scenario runs it. The script
    # writes into its cwd, so the repository stays clean.
    s1dir = tmp / "s1"
    s1dir.mkdir()
    b = subprocess.run(["sh", str(S1_BUILD)], capture_output=True, text=True,
                       cwd=s1dir, timeout=120)
    if b.returncode != 0:
        print("skip verify_s1_test: S1's build script failed")
        print(b.stderr[:300])
        return 0
    project = tmp / "project"
    project.mkdir()
    source = (s1dir / "slow.c").read_text()
    (project / "slow.c").write_text(source)

    patches = tmp / "patches"
    patches.mkdir()
    good = make_patch(patches / "fast.diff", source, FAST)
    bad = make_patch(patches / "wrong.diff", source, WRONG)

    build_cmd = "%s -O2 -g slow.c -o slow" % cname
    before = tree_hash(project)
    fail = 0

    def check(name, ok, detail=""):
        nonlocal fail
        if ok:
            print("ok verify-s1:", name)
        else:
            print("FAIL verify-s1:", name)
            if detail:
                print("     " + detail.replace("\n", "\n     ")[:900])
            fail += 1

    # 1. the agent's patch: same output, much faster -> KEEP
    r = run_verify(project, good, build_cmd, "./slow")
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    check("S1's fast patch is KEEP (exit 0)",
          r.returncode == 0 and doc.get("decision") == "KEEP"
          and doc.get("constraints_ok") is True,
          "rc=%s out=%s err=%s" % (r.returncode, r.stdout[:500], r.stderr[:300]))
    check("S1's fast patch reports the speedup",
          (doc.get("speedup_x") or 0) > 1.5
          and doc.get("baseline", {}).get("output_hash")
          == doc.get("candidate", {}).get("output_hash"),
          json.dumps(doc)[:500])

    # 2. the wrong patch: the output changes -> ROLLBACK
    r = run_verify(project, bad, build_cmd, "./slow")
    try:
        doc = json.loads(r.stdout)
    except Exception:
        doc = {}
    check("S1's wrong patch is ROLLBACK (exit 4)",
          r.returncode == 4 and doc.get("decision") == "ROLLBACK"
          and doc.get("reason") == "output-changed",
          "rc=%s out=%s err=%s" % (r.returncode, r.stdout[:500], r.stderr[:300]))

    # 3. the original project is untouched
    check("S1's project is byte-identical after the runs",
          tree_hash(project) == before, "the verify run wrote into the original")

    shutil.rmtree(tmp, ignore_errors=True)
    return fail


if __name__ == "__main__":
    sys.exit(main())
