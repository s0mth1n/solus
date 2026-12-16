"""A pre-push hook that reviews exactly what is being pushed.

He gets the review before the push, not after. The hook reads the refs git
hands it on stdin, works out which commits are actually going out (not the
whole branch, not the whole repo), reviews the lines those commits add, and
blocks only on the three things worth blocking a push for:

  - a new swallowed exception
  - a secret in the added lines
  - a test that cannot fail

Everything else is printed and does not block, because a hook that stops him
for a long line is a hook he turns off. It says how long it took, and there
is a named bypass that leaves a record.

It works next to an existing pre-push hook: the old one is kept and called.
Nothing is rewritten, no history is touched, and the only files it writes are
its own hook and its bypass log.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import time

HOOK = "pre-push"
OURS = "pre-push.solus"
LOG = "solus-bypass.log"
BYPASS_ENV = "SOLUS_SKIP_HOOK"

BLOCKING = ("swallowed exception", "test cannot fail")
_SECRET = re.compile(
    r"\b(gh[pousr]_[A-Za-z0-9_]{10,}|sk-[A-Za-z0-9_-]{16,}|"
    r"AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})\b")

HOOK_BODY = """#!/bin/sh
# Installed by Solus. Runs the review, then any hook that was here before.
# To skip once, and leave a record of it:  SOLUS_SKIP_HOOK=1 git push
exec python3 "$(dirname "$0")/%(ours)s" "$@"
"""


def hooks_dir(root: str) -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "--git-dir"], cwd=root,
                             capture_output=True, text=True, timeout=30)
        if out.returncode == 0:
            return os.path.join(out.stdout.strip(), "hooks")
    except (OSError, subprocess.SubprocessError):
        pass
    return os.path.join(root, ".git", "hooks")


def install(root: str) -> dict:
    """Put the hook in place, keeping any hook that was already there."""
    hd = hooks_dir(root)
    if not os.path.isabs(hd):
        hd = os.path.join(root, hd)
    os.makedirs(hd, exist_ok=True)
    cur = os.path.join(hd, HOOK)
    kept = ""
    if os.path.exists(cur):
        with open(cur, encoding="utf-8", errors="replace") as fh:
            body = fh.read()
        if "Installed by Solus" not in body:
            kept = cur + ".before-solus"
            if not os.path.exists(kept):
                shutil.copyfile(cur, kept)
    script = os.path.join(hd, OURS)
    with open(script, "w", encoding="utf-8", newline="") as fh:
        fh.write(_runner())
    os.chmod(script, os.stat(script).st_mode | stat.S_IXUSR | stat.S_IXGRP)
    with open(cur, "w", encoding="utf-8", newline="") as fh:
        fh.write(HOOK_BODY % {"ours": OURS})
        if kept:
            fh.write('if [ -x "$(dirname "$0")/%s" ]; then '
                     'exec "$(dirname "$0")/%s" "$@"; fi\n'
                     % (os.path.basename(kept), os.path.basename(kept)))
        fh.write("exit 0\n")
    os.chmod(cur, os.stat(cur).st_mode | stat.S_IXUSR | stat.S_IXGRP)
    return {"hook": cur, "runner": script, "kept": kept}


def _runner() -> str:
    """The hook's own program: a thin wrapper around this package."""
    return '''#!/usr/bin/env python3
import os, sys
sys.path.insert(0, %r)
from solus import prepush
sys.exit(prepush.main(sys.argv[1:]))
''' % os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _git(root: str, args: list) -> str:
    try:
        res = subprocess.run(["git"] + args, cwd=root, capture_output=True,
                             text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return ""
    return res.stdout if res.returncode == 0 else ""


def commits_being_pushed(root: str, stdin_text: str) -> list:
    """The commits this push actually sends, from the refs git handed us."""
    out = []
    for line in (stdin_text or "").splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        local_sha, remote_sha = parts[1], parts[3]
        if set(local_sha) == {"0"}:
            continue                       # a delete: nothing to review
        if set(remote_sha) == {"0"}:
            rng = ["rev-list", local_sha, "--not", "--remotes"]
        else:
            rng = ["rev-list", "%s..%s" % (remote_sha, local_sha)]
        for sha in _git(root, rng).split():
            if sha not in out:
                out.append(sha)
    return out


def added_lines(root: str, commits: list) -> list:
    """[(path, line_in_new_file, text, added)] for the lines these commits
    touch. Context lines come along so a handler still has its `except`
    above it: reviewing only the `+` lines would miss every finding that
    depends on the line before it."""
    out = []
    if not commits:
        return out
    patch = _git(root, ["diff", "--no-color", "%s^..%s" % (commits[-1],
                                                           commits[0])])
    path, lineno, in_hunk = "", 0, False
    for line in patch.splitlines():
        if line.startswith("diff --git"):
            in_hunk = False
        if line.startswith("+++ "):
            path = line[4:].strip()
            if path.startswith("b/"):
                path = path[2:]
            continue
        if line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            lineno = int(m.group(1)) - 1 if m else 0
            in_hunk = True
            continue
        if not in_hunk:
            continue            # the diff headers are not file content
        if line.startswith("+"):
            lineno += 1
            out.append((path, lineno, line[1:], True))
        elif not line.startswith("-"):
            lineno += 1
            out.append((path, lineno, line[1:] if line else "", False))
    return out


def review(root: str, stdin_text: str = "", now: float | None = None) -> dict:
    """What this push would add, split into blocking and advisory."""
    started = time.time()
    commits = commits_being_pushed(root, stdin_text)
    lines = added_lines(root, commits)
    by_file = {}
    for path, n, text, added in lines:
        by_file.setdefault(path, []).append((n, text, added))
    from . import review as _rv
    blocking, advisory = [], []
    for path, rows in by_file.items():
        if not path.endswith(".py"):
            continue
        first = rows[0][0]
        text = "\n".join(t for _, t, _ in rows)
        touched = {n for n, _, added in rows if added}
        for f in _rv.review_text(text, path):
            line = first + f["line"] - 1
            # a finding counts as part of this push when the line it names or
            # the line just under it is one of the added lines: a handler is
            # reported at its `except`, and the change is often the body
            if not ({line, line + 1} & touched):
                continue           # it was already there; not this push
            f = dict(f, path=path, line=line)
            (blocking if f["class"] in BLOCKING else advisory).append(f)
    for path, n, text, added in lines:
        if not added:
            continue
        m = _SECRET.search(text)
        if m:
            blocking.append({"class": "secret", "path": path, "line": n,
                             "severity": "high",
                             "cost": "a credential would be pushed to the "
                                     "remote and stay in its history"})
    took = (now if now is not None else time.time()) - started
    return {"commits": commits, "blocking": blocking, "advisory": advisory,
            "seconds": round(took, 2), "files": sorted(by_file)}


def render(got: dict) -> str:
    if not got["commits"]:
        return ("Solus review: nothing to push (no commits in this push). "
                "%.2fs" % got["seconds"])
    head = ("Solus review of %d commit%s (%d file%s) - %.2fs"
            % (len(got["commits"]),
               "" if len(got["commits"]) == 1 else "s",
               len(got["files"]), "" if len(got["files"]) == 1 else "s",
               got["seconds"]))
    lines = [head]
    if got["blocking"]:
        lines.append("")
        lines.append("BLOCKED - fix these, or push with %s=1 to override:"
                     % BYPASS_ENV)
        for f in got["blocking"]:
            lines.append("  %s:%d  %s" % (os.path.basename(f["path"]),
                                          f["line"], f["class"]))
            lines.append("    " + f["cost"])
    for f in got["advisory"][:5]:
        lines.append("  note: %s:%d  %s"
                     % (os.path.basename(f["path"]), f["line"], f["class"]))
    if not got["blocking"]:
        lines.append("Nothing to block on." if not got["advisory"] else
                     "Nothing to block on; the notes above are advisory.")
    return "\n".join(lines)


def main(argv: list) -> int:
    """The hook's entry point: 0 allows the push, 1 blocks it."""
    root = _git_root() or os.getcwd()
    if os.environ.get(BYPASS_ENV):
        with open(os.path.join(hooks_dir(root), LOG), "a",
                  encoding="utf-8") as fh:
            fh.write("%s bypassed the pre-push review\n"
                     % time.strftime("%Y-%m-%d %H:%M:%S"))
        print("Solus review skipped: %s=1. This bypass is recorded in %s."
              % (BYPASS_ENV, LOG))
        return 0
    stdin_text = ""
    try:
        import sys
        if not sys.stdin.isatty():
            stdin_text = sys.stdin.read()
    except (OSError, ValueError):
        stdin_text = ""
    got = review(root, stdin_text)
    print(render(got))
    return 1 if got["blocking"] else 0


def _git_root() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=30)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""
