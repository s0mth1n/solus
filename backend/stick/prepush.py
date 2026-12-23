"""A pre-push hook that reviews exactly what is being pushed.

He gets the review before the push, not after. The hook reads the refs git
hands it on stdin, works out which commits are actually going out (not the
whole branch, not the whole repo), reviews the lines those commits add, and
blocks only on the things worth blocking a push for:

  - a new swallowed exception
  - a secret in the added lines
  - a test that cannot fail
  - a doc the tree's own docs gate says the code contradicts

The docs rules are not here. They are backend/scripts/docs_truth.py, the
marker gate that already exists: this hook decides whether that gate has
anything to look at in this push, runs it, and blocks on what it says. One
checker, one copy of the rules, so the two cannot drift apart.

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
import sys
import time

HOOK = "pre-push"
OURS = "pre-push.solus"
LOG = "solus-bypass.log"
BYPASS_ENV = "SOLUS_SKIP_HOOK"

BLOCKING = ("swallowed exception", "test cannot fail", "doc contradiction",
            "docs check could not run")
_SECRET = re.compile(
    r"\b(gh[pousr]_[A-Za-z0-9_]{10,}|sk-[A-Za-z0-9_-]{16,}|"
    r"AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})\b")
# the docs gate this repo already has, and the code the docs make claims
# about: a change to either is a reason to run it
DOC_GATE = os.path.join("backend", "scripts", "docs_truth.py")
DOC_SUFFIX = ".md"
EVIDENCE_PREFIX = ("android/", "backend/stick/")
# what the gate prints for a claim whose backing is gone:
#   FAIL  docs/DESIGN.md:71  interfaces_as_built  - the file is not there
FAIL_LINE = re.compile(
    r"^FAIL\s+(?P<doc>[^:\s]+):(?P<line>\d+)\s+(?P<claim>\S+)"
    r"\s+-\s+(?P<detail>.+)$")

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
from stick import prepush
sys.exit(prepush.main(sys.argv[1:]))
''' % os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class GitUnavailable(RuntimeError):
    """git could not be run at all, so a check that uses it never ran.

    THE DIFFERENCE THIS EXISTS FOR (issue #185): _git answered "" both when git
    ran and printed nothing and when git could not run at all. A prepush check
    that never executed was therefore indistinguishable from one that ran and
    found nothing, which is the one outcome a gate must never report."""


def _run(root: str, args: list):
    """(returncode, stdout) for a git command, or GitUnavailable."""
    try:
        res = subprocess.run(["git"] + args, cwd=root, capture_output=True,
                             text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise GitUnavailable(str(e) or type(e).__name__) from e
    return res.returncode, res.stdout


def _git(root: str, args: list) -> str:
    """git's output, or "" when it ran and said nothing useful. A git that
    cannot run raises rather than answering empty: see GitUnavailable."""
    code, out = _run(root, args)
    return out if code == 0 else ""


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


def pushed_refs(stdin_text: str) -> list:
    """The local refs this push sends, from the lines git hands the hook."""
    out = []
    for line in (stdin_text or "").splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0] not in out:
            out.append(parts[0])
    return out


def default_branch(root: str) -> str:
    """The ref the remote calls its default branch, as main is here."""
    got = _git(root, ["symbolic-ref", "--short",
                      "refs/remotes/origin/HEAD"]).strip()
    name = got.split("/", 1)[-1] if got else ""
    return "refs/heads/" + (name or "main")


def _at_ref(root: str, ref: str, path: str) -> bool:
    """Is that path there at the commit being pushed? A doc the push deletes
    is not a doc to check."""
    return bool(_git(root, ["ls-tree", "--name-only", ref, path]).strip())


def changed_paths(root: str, commits: list) -> list:
    """Every path the push touches, including one it deletes."""
    if not commits:
        return []
    oldest = commits[-1]
    # exit 1 here is a real answer ("there is no parent"), not a failure to
    # run, so this one goes through _run: the two must not be conflated
    code, out = _run(root, ["rev-parse", "--verify", "--quiet",
                            "%s^" % oldest])
    base = out.strip() if code == 0 else ""
    if not base:
        base = _git(root, ["hash-object", "-t", "tree", "/dev/null"]).strip()
    return _git(root, ["diff", "--name-only", "%s..%s"
                       % (base, commits[0])]).split()


def docs_step(root: str, commits: list, changed: list,
              refs: list | None = None) -> dict:
    """Run the docs gate this tree has, when this push gives it work.

    Cheap when there is nothing to check, and it says why it did not run: a
    gate that goes quiet without saying so is a gate that has been turned
    off. A tree that does not carry the gate yet says that too, rather than
    passing the docs unchecked in silence - and a push to the default
    branch without the gate is refused, because that branch has to carry it.
    """
    started = time.time()
    got = {"ran": False, "why": "", "ref": commits[0] if commits else "",
           "findings": [], "docs": 0, "code": 0, "error": "", "note": "",
           "seconds": 0.0}
    if not commits:
        got["why"] = "there is no commit in this push"
        return got
    ref = commits[0]
    docs = [p for p in changed
            if p.endswith(DOC_SUFFIX) and _at_ref(root, ref, p)]
    code = [p for p in changed if p.startswith(EVIDENCE_PREFIX)]
    got["docs"], got["code"] = len(docs), len(code)
    if not docs and not code:
        got["why"] = ("this push touches no doc and no code the docs name "
                      "(%d file%s)"
                      % (len(changed), "" if len(changed) == 1 else "s"))
        return got
    gate = os.path.join(root, DOC_GATE)
    if not os.path.exists(gate):
        refs = refs or []
        main = default_branch(root)
        if main in refs or "refs/heads/main" in refs \
                or "refs/heads/master" in refs:
            # a branch that predates the gate may go up without it; the
            # default branch may not. There the docs gate is the point, so
            # its absence is the failure, not a quiet pass.
            got["ran"] = True
            got["error"] = ("%s is not in this tree and this push goes to "
                            "%s, which has to carry it" % (DOC_GATE, main))
            got["seconds"] = round(time.time() - started, 2)
            return got
        got["why"] = ("this tree has no docs gate yet (%s is not here), so "
                      "the docs in this push went unchecked" % DOC_GATE)
        return got
    try:
        res = subprocess.run([sys.executable, gate], cwd=root,
                             capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.SubprocessError) as e:
        got["ran"], got["error"] = True, str(e)
        got["seconds"] = round(time.time() - started, 2)
        return got
    got["ran"] = True
    for line in (res.stdout or "").splitlines():
        m = FAIL_LINE.match(line.strip())
        if m:
            got["findings"].append({
                "class": "doc contradiction", "path": m.group("doc"),
                "line": int(m.group("line")), "severity": "high",
                "cost": "%s: %s" % (m.group("claim"), m.group("detail"))})
    if res.returncode not in (0, 1):
        got["error"] = ("%s exited %d: %s"
                        % (DOC_GATE, res.returncode,
                           (res.stderr or res.stdout or "").strip()[:200]))
    elif res.returncode == 1 and not got["findings"]:
        got["error"] = ("%s failed and named nothing it could point at"
                        % DOC_GATE)
    dirty = _git(root, ["status", "--porcelain", "--", "*.md"]).strip()
    if dirty:
        got["note"] = ("the gate reads the working tree, which has "
                       "uncommitted changes in %d doc%s"
                       % (len(dirty.splitlines()),
                          "" if len(dirty.splitlines()) == 1 else "s"))
    got["seconds"] = round(time.time() - started, 2)
    return got


def review(root: str, stdin_text: str = "", now: float | None = None) -> dict:
    """What this push would add, split into blocking and advisory.

    A GIT THAT CANNOT RUN IS NOT A CLEAN PUSH (issue #185): the whole review
    needs git, so when it cannot run this answers with a blocking finding that
    says the push was not reviewed, and render() says the same in its first
    line rather than falling through to "nothing to push"."""
    started = time.time()
    try:
        return _review(root, stdin_text, started, now)
    except GitUnavailable as e:
        return {"commits": [], "advisory": [], "files": [], "docs": {},
                "seconds": round((now if now is not None else time.time())
                                 - started, 2),
                "git_error": str(e),
                "blocking": [{"class": "the push was not reviewed",
                              "path": "git", "line": 0, "severity": "high",
                              "cost": "git could not be run (%s), so nothing "
                                      "in this push was reviewed" % e}]}


def _review(root: str, stdin_text: str, started: float,
            now: float | None) -> dict:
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
    docs = docs_step(root, commits, changed_paths(root, commits),
                     pushed_refs(stdin_text))
    blocking += docs["findings"]
    if docs["error"]:
        blocking.append({"class": "docs check could not run", "path": "docs",
                         "line": 0, "severity": "high",
                         "cost": docs["error"]})
    took = (now if now is not None else time.time()) - started
    return {"commits": commits, "blocking": blocking, "advisory": advisory,
            "seconds": round(took, 2), "files": sorted(by_file),
            "docs": docs}


def render(got: dict) -> str:
    if got.get("git_error"):
        # NOT "nothing to push": that sentence is a claim the review never
        # earned (issue #185).
        return ("Solus review: NOT RUN - git could not be run (%s). This push "
                "was not reviewed." % got["git_error"])
    if not got["commits"]:
        return ("Solus review: nothing to push (no commits in this push). "
                "%.2fs" % got["seconds"])
    head = ("Solus review of %d commit%s (%d file%s) - %.2fs"
            % (len(got["commits"]),
               "" if len(got["commits"]) == 1 else "s",
               len(got["files"]), "" if len(got["files"]) == 1 else "s",
               got["seconds"]))
    lines = [head]
    d = got.get("docs") or {}
    if d:
        if not d["ran"]:
            lines.append("Docs: not checked - %s." % d["why"])
        elif d["error"]:
            lines.append("Docs: could not run - %s." % d["error"])
        else:
            lines.append("Docs: %s at %s, %d doc%s and %d code path%s in "
                         "this push, %d contradicted - %.2fs"
                         % (DOC_GATE, (d["ref"] or "")[:8], d["docs"],
                            "" if d["docs"] == 1 else "s", d["code"],
                            "" if d["code"] == 1 else "s",
                            len(d["findings"]), d["seconds"]))
        if d.get("note"):
            lines.append("  note: " + d["note"])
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
