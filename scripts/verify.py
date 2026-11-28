#!/usr/bin/env python3
"""aura-perf verify (aura-perf#55): gate a patch the USER wrote for a
non-Aura target.

The patch is applied to a temporary COPY of the project; the copy and
the unpatched copy are both built, the target command is run in each,
and the patch is kept only when the output is identical and the
candidate is fast enough. The original directory is never written to.

  aura-perf verify --patch p.diff --build 'gcc -O2 -g slow.c -o slow' \
      --cmd ./slow [--dir DIR] [--json] [--min-faster-pct N] \
      [--timeout SEC] [--build-timeout SEC] [--repeats N]

Exit codes (aura-perf#46):
  0 the patch is KEEP
  4 the patch is ROLLBACK (the target was not met)
  2 usage error
  3 tool failure (patch, build, timeout, command) with a "fix" when one
    exists
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from aura_perf_json import envelope

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_UNAVAILABLE = 3
EXIT_UNMET = 4

KIND = "verified-hypothesis"
HEAD_BYTES = 200
BUILD_TIMEOUT_DEFAULT = 120
RUN_TIMEOUT_DEFAULT = 60
COPY_IGNORE = shutil.ignore_patterns(".git", "out")
NO_PERF_ENVIRONMENT = {"perf": None, "profile_mode": "none", "event": None,
                        "callgraph": None, "degraded": True,
                        "degrade_reason": "no-perf-needed", "paranoid": None}


class UsageError(Exception):
    """Bad invocation: exit 2."""


class ToolError(Exception):
    """The gate could not run: exit 3."""

    def __init__(self, exit_reason, message, fix=None, **fields):
        super().__init__(message)
        self.exit_reason = exit_reason
        self.message = message
        self.fix = fix
        self.fields = fields


def copy_tree(src, dst):
    """Copy the project into dst, minus .git and out/."""
    shutil.copytree(src, dst, ignore=COPY_IGNORE, symlinks=True)


def run_tool(cmd, cwd, timeout):
    """Run a tool in cwd; return (rc, stdout, stderr)."""
    try:
        p = subprocess.run(cmd, cwd=str(cwd), capture_output=True,
                           text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def prepare_tree(original, tree, git=True):
    """A fresh copy of the original directory at tree."""
    if tree.exists():
        shutil.rmtree(tree)
    copy_tree(original, tree)
    if git and shutil.which("git"):
        # the copy has no .git (the original one is never copied), so
        # git apply gets an empty repo of its own
        run_tool(["git", "init", "-q"], tree, 60)


def apply_patch(original, tree, patch_file):
    """Apply the patch to tree: git apply, then patch -p1, then patch -p0.

    Every attempt starts from a fresh copy of the original directory, so
    a half applied patch never leaks into the next attempt. Returns the
    name of the tool that applied it.
    """
    attempts = []
    if shutil.which("git"):
        attempts.append((["git", "apply", str(patch_file)], "git apply"))
    if shutil.which("patch"):
        attempts.append((["patch", "-p1", "--batch", "--forward",
                          "--reject-file=-", "-i", str(patch_file)], "patch -p1"))
        attempts.append((["patch", "-p0", "--batch", "--forward",
                          "--reject-file=-", "-i", str(patch_file)], "patch -p0"))
    if not attempts:
        raise ToolError("patch-failed", "neither git nor patch is available",
                        fix="install git or patch")

    errors = []
    for cmd, name in attempts:
        # a fresh copy per attempt: a half applied patch never leaks
        # into the next one
        prepare_tree(original, tree)
        rc, out, err = run_tool(cmd, tree, 60)
        if rc == 0:
            return name
        detail = (err or out).strip()
        errors.append("%s: %s" % (name, detail if detail else "exit %d" % rc))
    raise ToolError("patch-failed", "the patch did not apply: " + errors[-1],
                    fix="check the patch paths and hunks (git diff -p1 style)",
                    patch_errors=errors)


def build(tree, build_cmd, timeout, side):
    """Build in the copy. A non-zero build is a tool failure."""
    try:
        p = subprocess.run(build_cmd, shell=True, cwd=str(tree),
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        out = e.stdout if isinstance(e.stdout, str) else ""
        err = e.stderr if isinstance(e.stderr, str) else ""
        raise ToolError("build-timeout", "the %s build timed out" % side,
                        fix="raise --build-timeout or make the build faster",
                        build_output=tail(out + err))
    if p.returncode != 0:
        raise ToolError("build-failed", "the %s build failed" % side,
                        fix="fix the compile errors shown in build_output",
                        build_output=tail(p.stdout + p.stderr))


def tail(text, lines=20):
    """The last lines of a log."""
    parts = [ln for ln in (text or "").splitlines() if ln.strip()]
    return "\n".join(parts[-lines:])


def hash_file(path):
    """sha256 and size of a file, read in chunks."""
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            size += len(chunk)
            h.update(chunk)
    return h.hexdigest(), size


def run_target(tree, cmd, timeout, outdir, name, repeats):
    """Run the target command in the copy; hash its output.

    The output goes to a file, not into memory: the target may print a
    lot. The fastest of `repeats` runs is the metric, so a cold start
    or a scheduling hiccup cannot fake a speedup.

    Taking the minimum is a biased estimator: it flatters both sides
    equally, which is what the "is this patch faster" question needs,
    but it is not a proof of a speedup. A gate that must prove one
    should compare medians over more runs, or ask for a margin wider
    than the run-to-run spread. `--repeats` is the knob.
    """
    stdout_path = outdir / (name + ".out")
    stderr_path = outdir / (name + ".err")

    def one_run():
        start = time.monotonic()
        with open(stdout_path, "wb") as so, open(stderr_path, "wb") as se:
            try:
                rc = subprocess.call(cmd, shell=True, cwd=str(tree),
                                     stdout=so, stderr=se, timeout=timeout)
            except subprocess.TimeoutExpired:
                raise ToolError("timeout", "the target command timed out",
                                fix="raise --timeout or make the command faster")
        wall_ms = (time.monotonic() - start) * 1000.0
        if rc != 0:
            reason = "cmd-missing" if rc == 127 else "cmd-failed"
            raise ToolError(reason, "the target command exited %d" % rc,
                            fix="the command must exist in the copied project and exit 0",
                            command_output=tail(read_tail(stderr_path)))
        return wall_ms

    wall_ms = min(one_run() for _ in range(repeats))
    out_hash, out_bytes = hash_file(stdout_path)
    err_hash, err_bytes = hash_file(stderr_path)
    with open(stdout_path, "rb") as f:
        head = f.read(HEAD_BYTES)
    return {
        "output_hash": out_hash,
        "output_bytes": out_bytes,
        "stderr_hash": err_hash,
        "stderr_bytes": err_bytes,
        "output_head": head.decode("utf-8", "replace"),
        "wall_ms": round(wall_ms, 3),
    }


def read_tail(path, limit=4096):
    """The last bytes of a file, decoded."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - limit))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def judge(base, cand, min_faster_pct):
    """KEEP when the output is identical and the candidate is fast enough."""
    constraints_ok = (base["output_hash"] == cand["output_hash"]
                      and base["output_bytes"] == cand["output_bytes"]
                      and base["stderr_hash"] == cand["stderr_hash"]
                      and base["stderr_bytes"] == cand["stderr_bytes"])
    base_ms = base["wall_ms"]
    cand_ms = cand["wall_ms"]
    speedup_x = round(base_ms / cand_ms, 4) if cand_ms > 0 else None
    if not constraints_ok:
        return "ROLLBACK", "output-changed", constraints_ok, speedup_x
    if cand_ms > base_ms:
        return "ROLLBACK", "slower", constraints_ok, speedup_x
    faster_pct = ((base_ms - cand_ms) / base_ms * 100.0) if base_ms > 0 else 0.0
    if faster_pct < min_faster_pct:
        return "ROLLBACK", "not-faster", constraints_ok, speedup_x
    return "KEEP", "ok", constraints_ok, speedup_x


def parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="aura-perf verify",
        description="gate a patch you wrote: apply it to a copy, build, run, compare.")
    parser.add_argument("--patch", required=True, help="the patch file to apply")
    parser.add_argument("--build", required=True, help="build command (shell)")
    parser.add_argument("--cmd", required=True, help="the command to measure (shell)")
    parser.add_argument("--dir", default=None,
                        help="the original project directory (default: cwd)")
    parser.add_argument("--json", action="store_true", help="one JSON envelope")
    parser.add_argument("--min-faster-pct", type=float, default=5.0,
                        help="how much faster the candidate must be (default 5)")
    parser.add_argument("--timeout", type=float, default=RUN_TIMEOUT_DEFAULT,
                        help="seconds per target run (default 60)")
    parser.add_argument("--build-timeout", type=float, default=None,
                        help="seconds for the build (default: max(120, --timeout))")
    parser.add_argument("--repeats", type=int, default=3,
                        help="measured runs per copy, the fastest wins (default 3)")
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        if e.code == 0:  # --help: argparse already printed it
            raise
        raise UsageError("bad arguments")
    if args.min_faster_pct < 0:
        raise UsageError("--min-faster-pct must not be negative")
    if args.timeout <= 0:
        raise UsageError("--timeout must be positive")
    if args.repeats < 1:
        raise UsageError("--repeats must be at least 1")
    if args.build_timeout is None:
        args.build_timeout = max(float(BUILD_TIMEOUT_DEFAULT), args.timeout)
    if args.build_timeout <= 0:
        raise UsageError("--build-timeout must be positive")
    return args


def human(doc):
    """A few human lines instead of the JSON envelope."""
    base = doc.get("baseline") or {}
    cand = doc.get("candidate") or {}
    print("verify: %s (%s)" % (doc.get("decision"), doc.get("reason")))
    if base.get("wall_ms") is not None:
        print("  baseline  %8.1f ms  output %s (%d bytes)"
              % (base["wall_ms"], (base.get("output_hash") or "")[:12],
                 base.get("output_bytes", 0)))
    if cand.get("wall_ms") is not None:
        print("  candidate %8.1f ms  output %s (%d bytes)"
              % (cand["wall_ms"], (cand.get("output_hash") or "")[:12],
                 cand.get("output_bytes", 0)))
    speed = doc.get("speedup_x")
    if speed is not None:
        print("  speedup %.3fx  (needs %.1f%% faster, output identical: %s)"
              % (speed, doc.get("min_faster_pct", 0),
                 "yes" if doc.get("constraints_ok") else "no"))
    if doc.get("error"):
        print("  %s" % doc["error"])
    if doc.get("fix"):
        print("  fix: %s" % doc["fix"])


def fail(args, exit_reason, message, fix=None, artifacts=None, **fields):
    """A tool failure (exit 3) or usage error (exit 2), as one envelope."""
    code = EXIT_USAGE if exit_reason == "usage" else EXIT_UNAVAILABLE
    doc = envelope(KIND, ok=False, exit_reason=exit_reason,
                   artifacts=artifacts or {},
                   environment=dict(NO_PERF_ENVIRONMENT),
                   error=message, decision="ROLLBACK", reason=exit_reason,
                   constraints_ok=False, speedup_x=None,
                   min_faster_pct=getattr(args, "min_faster_pct", 5.0),
                   patch=getattr(args, "patch", None),
                   build=getattr(args, "build", None),
                   cmd=getattr(args, "cmd", None))
    if fix:
        doc["fix"] = fix
    doc.update(fields)
    if getattr(args, "json", False):
        print(json.dumps(doc, indent=2, ensure_ascii=False))
    else:
        print("verify: %s: %s" % (exit_reason, message), file=sys.stderr)
        if fix:
            print("verify: fix: %s" % fix, file=sys.stderr)
    return code


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    try:
        args = parse_args(argv)
    except UsageError as e:
        doc = envelope(KIND, ok=False, exit_reason="usage", artifacts={},
                       environment=dict(NO_PERF_ENVIRONMENT), error=str(e),
                       fix="aura-perf verify --patch P --build B --cmd C")
        if as_json:
            print(json.dumps(doc, indent=2, ensure_ascii=False))
        else:
            print("verify: %s" % e, file=sys.stderr)
            print("usage: aura-perf verify --patch P --build B --cmd C "
                  "[--dir DIR] [--json]", file=sys.stderr)
        return EXIT_USAGE
    except SystemExit:  # --help
        return EXIT_OK

    original = Path(args.dir).resolve() if args.dir else Path.cwd().resolve()
    patch_file = Path(args.patch)
    if not patch_file.is_absolute():
        patch_file = (Path.cwd() / patch_file).resolve()
    if not original.is_dir():
        return fail(args, "usage", "no such directory: %s" % original,
                    fix="pass --dir with the project directory")
    if not patch_file.is_file():
        return fail(args, "usage", "no such patch file: %s" % patch_file,
                    fix="pass --patch with the patch file")

    workdir = Path(tempfile.mkdtemp(prefix="aura-perf-verify-"))
    artifacts = {"workdir": str(workdir)}
    # Two copies, side by side, at paths of the same length, so the
    # command sees the same cwd depth and the same relative paths in
    # both runs.
    base_tree = workdir / "base" / "proj"
    cand_tree = workdir / "cand" / "proj"
    try:
        # The patch is applied first: a patch that does not apply is
        # cheap to find and must not cost a build.
        tool = apply_patch(original, cand_tree, patch_file)

        # baseline: the unmodified copy
        prepare_tree(original, base_tree)
        build(base_tree, args.build, args.build_timeout, "baseline")
        base = run_target(base_tree, args.cmd, args.timeout, workdir,
                          "baseline", args.repeats)

        # candidate: the patched copy
        build(cand_tree, args.build, args.build_timeout, "candidate")
        cand = run_target(cand_tree, args.cmd, args.timeout, workdir,
                          "patched", args.repeats)
        decision, reason, constraints_ok, speedup_x = judge(
            base, cand, args.min_faster_pct)
    except ToolError as e:
        return fail(args, e.exit_reason, e.message, fix=e.fix,
                    artifacts=artifacts, **e.fields)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    doc = envelope(
        KIND,
        ok=(decision == "KEEP"),
        exit_reason="ok" if decision == "KEEP" else "target-not-met",
        artifacts=artifacts,
        environment=dict(NO_PERF_ENVIRONMENT),
        decision=decision,
        reason=reason,
        baseline=base,
        candidate=cand,
        speedup_x=speedup_x,
        constraints_ok=constraints_ok,
        min_faster_pct=args.min_faster_pct,
        patch=str(patch_file),
        build=args.build,
        cmd=args.cmd,
        dir=str(original),
        patch_tool=tool,
    )
    if args.json:
        print(json.dumps(doc, indent=2, ensure_ascii=False))
    else:
        human(doc)
    return EXIT_OK if decision == "KEEP" else EXIT_UNMET


if __name__ == "__main__":
    sys.exit(main())
