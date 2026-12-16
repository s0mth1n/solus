"""Review a change, not a file.

A file review answers "what is wrong with this file". A change review answers
"what is this change doing to the file" - which is the question he actually
has when an agent hands him a diff: did this introduce the problem, make an
existing one worse, or leave something behind that nothing uses now.

The change is read with git diff (unstaged, staged, or a branch against its
base) and nothing is written to the repo. Every added line keeps its line
number in the NEW version, so a finding points at a line he can open.

Two checks only make sense on a change:
  - a removal that takes the last caller of a function says so, because the
    function is now dead code and the removal may not have meant that;
  - a new def whose name already exists elsewhere in the repo is a
    duplicate, and the finding names where the original already is.
"""
from __future__ import annotations

import os
import re
import subprocess

from . import review

MAX_BYTES = 400_000
MAX_FINDINGS = 40
_HIGH, _MEDIUM, _LOW = review.HIGH, review.MEDIUM, review.LOW
_RANK = {_HIGH: 0, _MEDIUM: 1, _LOW: 2}


class DiffError(Exception):
    """The change could not be read, and this is why."""


def git_root(start: str) -> str:
    """The repo a path is inside, so a diff path can be joined to it."""
    d = os.path.abspath(start or ".")
    for _ in range(8):
        if os.path.isdir(os.path.join(d, ".git")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return os.path.abspath(start or ".")


def _git(root: str, args: list) -> str:
    try:
        res = subprocess.run(["git"] + args, cwd=root, capture_output=True,
                             text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise DiffError("I could not read the change with git: %s" % e)
    if res.returncode != 0:
        raise DiffError("git could not show the change: %s"
                        % (res.stderr or res.stdout or "").strip()[:300])
    return res.stdout


def read_change(root: str, staged: bool = False, base: str = "") -> str:
    """The patch for this change. Reads only: git diff never writes."""
    if base:
        return _git(root, ["diff", "--no-color", "%s...HEAD" % base])
    if staged:
        return _git(root, ["diff", "--no-color", "--cached"])
    return _git(root, ["diff", "--no-color"])


def describe_change(root: str, staged: bool = False, base: str = "") -> str:
    if base:
        return "the change on this branch against %s" % base
    if staged:
        return "the staged change"
    return "the uncommitted change"


def _hunks(patch: str) -> list:
    """[{path, added: [(line_no, text)], removed: [text], touched: set}]"""
    out, cur, lineno = [], None, 0
    for line in patch.splitlines():
        if line.startswith("+++ "):
            path = line[4:].strip()
            if path.startswith("b/"):
                path = path[2:]
            cur = {"path": path, "added": [], "removed": [],
                   "touched": set(), "new": path != "/dev/null"}
            out.append(cur)
            continue
        if cur is None:
            continue
        if line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            lineno = int(m.group(1)) - 1 if m else 0
            continue
        if line.startswith("+"):
            lineno += 1
            cur["added"].append((lineno, line[1:]))
            cur["touched"].add(lineno)
        elif line.startswith("-"):
            # where the removal sits in the NEW file: the next added line
            cur["removed"].append((lineno + 1, line[1:]))
        else:
            lineno += 1
    return [h for h in out if h["path"] != "/dev/null"]


def _why_introduced(text: str) -> str:
    return text


def _duplicate_helper(root: str, path: str, added: list) -> list:
    """A new def whose name already exists elsewhere in the repo."""
    out = []
    for lineno, text in added:
        m = re.match(r"\s*(async\s+)?def\s+(\w+)\s*\(", text)
        if not m:
            continue
        name = m.group(2)
        if name.startswith("_"):
            continue
        where = _find_def(root, name,
                          skip=os.path.join(root, path))
        if where:
            out.append({"class": "duplicate helper", "path": path,
                        "line": lineno, "severity": _MEDIUM,
                        "attribution": "introduced",
                        "cost": "this adds a second %s when there is already "
                                "one at %s, so a fix to one will not reach "
                                "the other" % (name, where)})
    return out


def _find_def(root: str, name: str, skip: str = "") -> str:
    pat = re.compile(r"^\s*(async\s+)?def\s+%s\s*\(" % re.escape(name))
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if not d.startswith(".") and d not in
                       ("__pycache__", "node_modules", "out")]
        for fn in filenames:
            if not fn.endswith(".py"):
                continue
            p = os.path.join(dirpath, fn)
            if os.path.abspath(p) == os.path.abspath(skip):
                continue
            try:
                if os.path.getsize(p) > MAX_BYTES:
                    continue
                with open(p, encoding="utf-8", errors="replace") as fh:
                    for i, line in enumerate(fh, 1):
                        if pat.match(line):
                            return "%s:%d" % (os.path.relpath(p, root), i)
            except OSError:
                continue
    return ""


def _last_caller(root: str, path: str, removed: list) -> list:
    """A removal that leaves a function with no caller anywhere."""
    out = []
    calls = {}
    for at, text in removed:
        calls.setdefault(at, []).append(text)
    first_at = min(calls) if calls else 1
    removed_text = [t for _, t in removed]
    names = set()
    for text in removed_text:
        for m in re.finditer(r"\b(\w+)\s*\(", text):
            names.add(m.group(1))
    if not names:
        return out
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            now = fh.read(MAX_BYTES)
    except OSError:
        return out
    for name in sorted(names):
        if name in ("if", "for", "while", "return", "print", "len", "str",
                    "int", "list", "dict", "set", "open", "range", "sorted",
                    "super", "isinstance", "Exception", "ValueError"):
            continue
        # a call, not the definition: `def helper(` is not a caller
        defn = re.compile(r"\s*(async\s+)?def\s+%s\s*\(" % re.escape(name))
        still_called = [ln for ln in now.splitlines()
                        if re.search(r"\b%s\s*\(" % re.escape(name), ln)
                        and not defn.match(ln)]
        if still_called:
            continue
        # the definition is usually in the same file, so the search includes it
        where = _find_def(root, name)
        if where:
            out.append({"class": "left behind", "path": path,
                        "line": first_at,
                        "severity": _MEDIUM, "attribution": "left behind",
                        "cost": "this removes the last call to %s, which is "
                                "still defined at %s, so it is now dead code"
                                % (name, where)})
    return out


def _made_worse(hunk: dict, file_text: str) -> list:
    """A change that routes an existing risky line through new code."""
    out = []
    touched = hunk["touched"]
    if not touched:
        return out
    lines = file_text.splitlines()
    for f in review.review_text(file_text, hunk["path"]):
        if f["line"] in touched:
            f = dict(f)
            f["attribution"] = "introduced"
            out.append(f)
            continue
        if any(abs(f["line"] - t) == 1 for t in touched):
            f = dict(f)
            f["attribution"] = "made worse"
            f["cost"] = ("the change touches the line next to this one, so "
                         "it now runs through new code: " + f["cost"])
            out.append(f)
    return out


def review_change(root: str, staged: bool = False, base: str = "") -> dict:
    """The findings about this change, ranked the same way as a file."""
    patch = read_change(root, staged, base)
    res = {"what": describe_change(root, staged, base), "files": [],
           "findings": [], "patch": patch, "text": ""}
    hunks = _hunks(patch)
    if not hunks:
        res["text"] = ("I read %s and it changes nothing, so there is nothing "
                       "to review." % res["what"])
        return res
    res["files"] = [h["path"] for h in hunks]
    for h in hunks:
        path = os.path.join(root, h["path"])
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                file_text = fh.read(MAX_BYTES)
        except OSError:
            file_text = "\n".join(t for _, t in h["added"])
        for f in _made_worse(h, file_text):
            res["findings"].append(f)
        res["findings"].extend(_duplicate_helper(root, h["path"], h["added"]))
        res["findings"].extend(_last_caller(root, path, h["removed"]))
    seen, uniq = set(), []
    for f in res["findings"]:
        key = (f["class"], f["path"], f["line"])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(f)
    uniq.sort(key=lambda f: (_RANK.get(f["severity"], 9), f["path"],
                             f["line"]))
    res["findings"] = uniq[:MAX_FINDINGS]
    res["text"] = _render(res)
    return res


def _render(res: dict) -> str:
    lines = ["I reviewed %s (%d file%s). I did not change anything."
             % (res["what"], len(res["files"]),
                "" if len(res["files"]) == 1 else "s")]
    finds = res["findings"]
    if not finds:
        lines.append("")
        lines.append("Nothing in this change looks like it would cost you "
                     "anything. That is the whole finding: I would rather say "
                     "that than invent one.")
        return "\n".join(lines)
    lines.append("")
    lines.append("%d thing%s in this change, worst first:"
                 % (len(finds), "" if len(finds) == 1 else "s"))
    for f in finds:
        lines.append("")
        lines.append("%s - %s:%d - %s (%s)"
                     % (f["severity"].upper(), os.path.basename(f["path"]),
                        f["line"], f["class"], f.get("attribution", "")))
        lines.append("  " + f["cost"])
    return "\n".join(lines)
