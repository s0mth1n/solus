"""Judge a change against the debt that was already there.

The sweep says what the repo has. The question before a change lands is
different: what did THIS add. So the same per-file checks run over the file
as it is and over the file as the base had it, and the two counts are
compared - added, removed, or already there.

What it will not do is pretend. Dead code needs a whole-repo sweep, so it is
not judged from a change; a file with no base version (untracked, or a base
that cannot be read) is reported as not comparable instead of being counted
as all-new.

Reading is git show and git diff: no git write anywhere here.
"""
from __future__ import annotations

import os
import subprocess
import tempfile

from . import hygiene

# classes a single file can answer for on its own
PER_FILE = ("swallowed exception", "test cannot fail", "resource leak",
            "unrecorded decision", "unhandled path", "race")


class GateError(Exception):
    """The change could not be read, and this is why."""


def _git(root: str, args: list) -> str:
    try:
        res = subprocess.run(["git"] + args, cwd=root, capture_output=True,
                             text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise GateError("I could not read the change with git: %s" % e)
    if res.returncode != 0:
        raise GateError("git could not show the change: %s"
                        % (res.stderr or res.stdout or "").strip()[:300])
    return res.stdout


def _touched(root: str, staged: bool, base: str) -> list:
    if base:
        out = _git(root, ["diff", "--name-only", "%s...HEAD" % base])
    elif staged:
        out = _git(root, ["diff", "--name-only", "--cached"])
    else:
        out = _git(root, ["diff", "--name-only"])
    return [p for p in out.splitlines() if p.endswith(".py")]


def _base_text(root: str, path: str, staged: bool, base: str) -> str:
    """The file as the base had it. Raises GateError when there is no base."""
    # staged means the index is the new side, so the base is HEAD; unstaged
    # means the worktree is the new side, so the base is the index
    ref = ("%s:%s" % (base, path)) if base else ("HEAD:%s" % path if staged
                                                 else ":%s" % path)
    try:
        return _git(root, ["show", ref])
    except GateError as e:
        raise GateError("no base version of %s (%s)" % (path, e))


def _counts(texts: dict) -> dict:
    """{(class, path): count} for the classes a single file can answer."""
    out = {}
    for path, text in texts.items():
        for f in hygiene.review.review_text(text, path):
            if f["class"] not in PER_FILE:
                continue
            key = (f["class"], path)
            out[key] = out.get(key, 0) + 1
        for f in _todos(text, path):
            key = (f["class"], path)
            out[key] = out.get(key, 0) + 1
    return out


def _todos(text: str, path: str) -> list:
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        if hygiene._TODO.search(line):
            out.append({"class": "unrecorded decision", "path": path,
                        "line": i})
    return out


def score(root: str, staged: bool = False, base: str = "") -> dict:
    """What this change added, removed, and left as it was."""
    touched = _touched(root, staged, base)
    res = {"what": ("the change against %s" % base if base else
                    "the staged change" if staged else "the uncommitted "
                    "change"),
           "files": touched, "added": [], "removed": [], "existing": [],
           "uncomparable": [], "text": ""}
    if not touched:
        res["text"] = ("I read %s and it changes no python file, so there is "
                       "nothing to score." % res["what"])
        return res
    now_texts, base_texts = {}, {}
    for path in touched:
        full = os.path.join(root, path)
        try:
            with open(full, encoding="utf-8", errors="replace") as fh:
                now_texts[path] = fh.read()
        except OSError:
            res["uncomparable"].append("%s (I could not read it now)" % path)
            continue
        try:
            base_texts[path] = _base_text(root, path, staged, base)
        except GateError as e:
            res["uncomparable"].append(str(e))
    # A FILE WITH NO BASE IS NOT SCORED AT ALL: counting it would report
    # every line in it as new, which is the one thing this must not do.
    both = {p: t for p, t in now_texts.items() if p in base_texts}
    now = _counts(both)
    was = _counts({p: t for p, t in base_texts.items() if p in both})
    for key in sorted(set(now) | set(was)):
        cls, path = key
        n, b = now.get(key, 0), was.get(key, 0)
        if n > b:
            res["added"].append({"class": cls, "path": path, "was": b,
                                 "now": n, "delta": n - b})
        elif n < b:
            res["removed"].append({"class": cls, "path": path, "was": b,
                                   "now": n, "delta": b - n})
        elif n:
            res["existing"].append({"class": cls, "path": path, "was": b,
                                    "now": n})
    res["dead_code_judged"] = False
    res["text"] = render(res)
    return res


def render(res: dict) -> str:
    lines = ["Scoring %s (%d python file%s). I changed nothing."
             % (res["what"], len(res["files"]),
                "" if len(res["files"]) == 1 else "s")]
    if res["uncomparable"]:
        lines.append("")
        lines.append("I could not compare: " + "; ".join(
            res["uncomparable"][:4]) +
            ". Anything in those files is not counted as new or as old.")
    if not res["added"] and not res["removed"] and not res["existing"]:
        lines.append("")
        lines.append("This change adds nothing that would cost him later, and "
                     "removes nothing either.")
        lines.append("")
        lines.append("I did not judge dead code: that needs a whole-repo "
                     "sweep, not a change.")
        return "\n".join(lines)
    if res["added"]:
        lines.append("")
        lines.append("New in this change:")
        for a in res["added"]:
            lines.append("  %s - %s - %d now, %d before"
                         % (a["class"], os.path.basename(a["path"]),
                            a["now"], a["was"]))
    if res["removed"]:
        lines.append("")
        lines.append("Removed by this change (the good direction):")
        for a in res["removed"]:
            lines.append("  %s - %s - %d now, %d before"
                         % (a["class"], os.path.basename(a["path"]),
                            a["now"], a["was"]))
    if res["existing"]:
        lines.append("")
        lines.append("Already there before this change, untouched:")
        for a in res["existing"]:
            lines.append("  %s - %s - %d"
                         % (a["class"], os.path.basename(a["path"]), a["now"]))
    lines.append("")
    lines.append("I did not judge dead code: that needs a whole-repo sweep, "
                 "not a change.")
    return "\n".join(lines)
