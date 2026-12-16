"""A conventions file derived from what the code already does.

His repo writes none of its own rules down, and inventing his opinions is not
this job. What the code does consistently is a different matter: it can be
counted. So each rule here is derived from the code, carries the count behind
it, and names its exceptions rather than smoothing them over.

A practice is only written as a rule when the code already follows it in most
places. A rule with no evidence behind it does not go in the file at all.

The file says, at the top, that it is a proposal, and it keeps the two kinds
apart: rules read off the code, and suggestions, which are marked as mine and
are never presented as something he decided.
"""
from __future__ import annotations

import ast
import os
import re
import time

MAX_FILES = 400
MIN_SHARE = 0.60          # below this it is not a practice, it is noise
CLEAN_SHARE = 0.90        # at or above this, the exceptions are named

SKIP_DIRS = {".git", "__pycache__", "node_modules", "out", ".venv", "venv",
             "build", "dist", ".pytest_cache"}


def _files(root: str) -> list:
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames
                             if d not in SKIP_DIRS and not d.startswith("."))
        for fn in sorted(filenames):
            if fn.endswith(".py"):
                out.append(os.path.join(dirpath, fn))
            if len(out) >= MAX_FILES:
                return out
    return out


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _count_calls(files: list, pattern: str, needs: str) -> dict:
    """How many places use `pattern`, and how many of those also carry
    `needs` within the next two lines."""
    with_it, without = 0, []
    for path, text in files:
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if not re.search(pattern, line):
                continue
            window = "\n".join(lines[i:i + 3])
            if re.search(needs, window):
                with_it += 1
            else:
                without.append((path, i + 1))
    return {"with": with_it, "without": without}


def _handlers(files: list) -> dict:
    """How many except blocks say what went wrong, and how many say nothing."""
    quiet, loud = [], 0
    for path, text in files:
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if not re.match(r"\s*except\b", line):
                continue
            body = [ln.strip() for ln in lines[i + 1:i + 4]
                    if ln.strip() and not ln.strip().startswith("#")]
            if body and body[0] in ("pass", "...", "continue", "return None",
                                    "return"):
                quiet.append((path, i + 1))
            else:
                loud += 1
    return {"quiet": quiet, "loud": loud}


def _docstrings(files: list) -> dict:
    with_doc, without = 0, []
    for path, text in files:
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name.startswith("_"):
                continue
            if ast.get_docstring(node):
                with_doc += 1
            else:
                without.append((path, node.lineno))
    return {"with": with_doc, "without": without}


def derive(root: str) -> dict:
    """Every practice the code follows, with its count and its exceptions."""
    paths = _files(root)
    files = [(p, _read(p)) for p in paths]
    out = {"files": len(paths), "rules": [], "not_rules": [], "text": ""}

    def add(text, total, good, exceptions, why):
        if total == 0:
            return
        share = good / total
        item = {"rule": text, "total": total, "good": good,
                "share": round(share, 3), "why": why,
                "exceptions": exceptions[:8],
                "exception_count": len(exceptions)}
        if share >= MIN_SHARE:
            out["rules"].append(item)
        else:
            out["not_rules"].append(item)

    m = _count_calls(files, r"os\.makedirs\(", r"exist_ok")
    add("`os.makedirs(` with `exist_ok`",
        m["with"] + len(m["without"]), m["with"], m["without"],
        "a second run would otherwise raise")

    s = _count_calls(files, r"subprocess\.(run|call|check_output)\(",
                     r"timeout=")
    add("`subprocess.run(` with `timeout=`",
        s["with"] + len(s["without"]), s["with"], s["without"],
        "a child that hangs would otherwise hold the run")

    h = _handlers(files)
    add("an `except` that does something with the error",
        h["loud"] + len(h["quiet"]), h["loud"], h["quiet"],
        "a silent handler makes a failure look like a success")

    d = _docstrings(files)
    add("a docstring on every public function",
        d["with"] + len(d["without"]), d["with"], d["without"],
        "the next reader has to guess otherwise")

    open_with = _count_calls(files, r"(?<![\w.])open\(", r"with open\(")
    add("`open(` inside a `with`",
        open_with["with"] + len(open_with["without"]), open_with["with"],
        open_with["without"], "a file left open leaks handles on a long run")

    out["text"] = render(out, root)
    return out


def render(got: dict, root: str) -> str:
    """The proposal, short enough to read, one line per rule."""
    lines = ["# CONVENTIONS (proposal)", "",
             "This is a PROPOSAL, not his decision. Every rule below was read "
             "off the code in %s on %s and carries the count behind it. The "
             "suggestions at the end are mine and are marked as mine."
             % (os.path.basename(root.rstrip("/")) or root,
                time.strftime("%Y-%m-%d")), "",
             "## What the code already does (%d files read)" % got["files"],
             ""]
    if not got["rules"]:
        lines.append("Nothing is done consistently enough to write down.")
    for r in got["rules"]:
        if r["share"] >= CLEAN_SHARE:
            lines.append("- **Never** %s. %d of %d places already do it; it "
                         "matters because %s."
                         % (r["rule"].split(" with ")[0].replace("`", "`")
                            if False else r["rule"], r["good"], r["total"],
                            r["why"]))
        else:
            lines.append("- **Prefer** %s. %d of %d places do it, and %d do "
                         "not: %s."
                         % (r["rule"], r["good"], r["total"],
                            r["exception_count"], r["why"]))
    if got["not_rules"]:
        lines.append("")
        lines.append("### Followed by some files and not others")
        for r in got["not_rules"]:
            lines.append("- %s - %d of %d places, so it is not a rule yet."
                         % (r["rule"], r["good"], r["total"]))
    lines.append("")
    lines.append("## Exceptions, named")
    for r in got["rules"]:
        if not r["exceptions"]:
            continue
        lines.append("- %s: %s%s"
                     % (r["rule"],
                        ", ".join("%s:%d" % (os.path.basename(p), n)
                                  for p, n in r["exceptions"][:5]),
                        " and %d more" % (r["exception_count"] - 5)
                        if r["exception_count"] > 5 else ""))
    lines.append("")
    lines.append("## My suggestions (mine, not derived from the code)")
    lines.append("- Add a test for every module that has none: I have not "
                 "counted this, so it is a suggestion and not a rule.")
    lines.append("")
    lines.append("Delete any line you disagree with; the file is only useful "
                 "if it says what you actually want.")
    return "\n".join(lines)


def write(root: str, path: str = "") -> dict:
    """Write the proposal, and never over an existing file."""
    dest = path or os.path.join(root, "CONVENTIONS.md")
    if os.path.exists(dest):
        raise FileExistsError("there is already a %s; I will not overwrite a "
                              "file that may be his" % os.path.basename(dest))
    got = derive(root)
    with open(dest, "w", encoding="utf-8", newline="") as fh:
        fh.write(got["text"] + "\n")
    got["path"] = dest
    return got
