"""One sweep over a repo, for the things that cost him later.

Not a style pass. What is reported is what bites months from now: a function
nobody calls any more, a helper that now exists twice so a fix only reaches
one of them, a test that cannot fail, an except that hides a real failure,
and a TODO that names a decision nobody made.

The dead-code check is the one that can embarrass a tool, so it is
deliberately conservative and it says what it refused to judge: a name that
appears in any string, in a getattr call, in __all__ or an __init__.py, on a
decorated function, or as an attribute of something is not reported as dead.
The counts of those are in the report, because a tool that quietly decides
not to look is worse than one that says it did not look.
"""
from __future__ import annotations

import ast
import os
import re

from . import review

MAX_FILES = 400
MAX_BYTES = 400_000
MAX_FINDINGS = 60
SKIP_DIRS = {".git", "__pycache__", "node_modules", "out", ".venv", "venv",
             "build", "dist", ".mypy_cache", ".pytest_cache"}

HIGH, MEDIUM, LOW = review.HIGH, review.MEDIUM, review.LOW
_RANK = {HIGH: 0, MEDIUM: 1, LOW: 2}
# inside a severity, the classes that cost more come first: code nothing calls
# and a failure that cannot be seen beat a file handle left open
_CLASS_RANK = {"swallowed exception": 0, "test cannot fail": 0,
               "never called": 1, "defined twice": 2, "resource leak": 3,
               "unrecorded decision": 4}

_TODO = re.compile(r"(?://|#)\s*(TODO|FIXME|XXX|HACK)\b[:\s]*(.*)", re.I)
_CALL = re.compile(r"\b(\w+)\s*\(")


def _files(root: str) -> list:
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames
                             if d not in SKIP_DIRS and not d.startswith("."))
        for fn in sorted(filenames):
            if fn.endswith(".py"):
                p = os.path.join(dirpath, fn)
                try:
                    if os.path.getsize(p) <= MAX_BYTES:
                        out.append(p)
                except OSError:
                    continue
            if len(out) >= MAX_FILES:
                return out
    return out


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read(MAX_BYTES)
    except OSError:
        return ""


def _defs(path: str, text: str) -> list:
    """[(name, line, decorated, top)] for every function in this file.

    `top` means defined at module level. A method is not judged: it is
    reached through an object, and a sweep that calls `handle_data` dead
    because nothing writes that name is wrong more often than right.
    """
    out = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return out
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append((node.name, node.lineno, bool(node.decorator_list),
                        True))
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append((sub.name, sub.lineno, True, False))
    return out


def _uses(path: str, text: str) -> set:
    """Every name this file uses anywhere except on its own def lines."""
    used = set()
    for i, line in enumerate(text.splitlines(), 1):
        if re.match(r"\s*(async\s+)?def\s+\w+", line):
            continue
        for m in _CALL.finditer(line):
            used.add(m.group(1))
        for m in re.finditer(r"\b(\w+)\b", line):
            used.add(m.group(1))
    return used


def _bodies(text: str) -> dict:
    """{name: source} for each module-level function, to compare duplicates."""
    out = {}
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return out
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            try:
                out[node.name] = ast.get_source_segment(text, node) or ""
            except Exception:                 # noqa: BLE001 - best effort
                continue
    return out


def _norm(src: str) -> str:
    return " ".join((src or "").split())


def _public_names(root: str, texts: dict) -> set:
    """Names exported: __all__, or anything importable from an __init__."""
    out = set()
    for path, text in texts.items():
        if not os.path.basename(path).startswith("__init__"):
            continue
        out |= set(re.findall(r'"(\w+)"', text))
        out |= set(re.findall(r"'(\w+)'", text))
        out |= set(re.findall(r"^\s*from\s+\S+\s+import\s+(.+)$", text,
                              re.M))
    return out


def sweep(root: str) -> dict:
    """The whole report: findings, what was skipped, and why."""
    res = {"root": root, "files": 0, "findings": [], "skipped": {},
           "text": ""}
    paths = _files(root)
    texts = {p: _read(p) for p in paths}
    res["files"] = len(paths)
    strings = set()
    for text in texts.values():
        strings |= set(re.findall(r"['\"]([A-Za-z_]\w*)['\"]", text))
        strings |= set(re.findall(r"getattr\([^,]+,\s*['\"](\w+)['\"]", text))
    public = _public_names(root, texts)

    defs = {}
    used = set()
    for p, text in texts.items():
        defs[p] = _defs(p, text)
        used |= _uses(p, text)
    defined = {}
    for p, items in defs.items():
        for name, line, deco, top in items:
            if not top:
                continue                  # a method: not judged here
            defined.setdefault(name, []).append((p, line, deco))

    skipped = {"string": 0, "public": 0, "decorated": 0, "dunder": 0,
               "test": 0}
    for name, where in defined.items():
        for p, line, deco in where:
            base = os.path.basename(p)
            if name.startswith("__") and name.endswith("__"):
                skipped["dunder"] += 1
                continue
            if name == "main":
                # an entry point is called by the interpreter, not by code
                skipped["entry"] = skipped.get("entry", 0) + 1
                continue
            if name.startswith("test_") or "/tests/" in p.replace(os.sep, "/"):
                skipped["test"] += 1
                continue
            if deco:
                skipped["decorated"] += 1        # a route or a fixture
                continue
            if name in public:
                skipped["public"] += 1
                continue
            if name in strings:
                skipped["string"] += 1           # called by name, or by getattr
                continue
            if name in used:
                continue
            if name.startswith("_"):
                skipped["public"] += 1
                continue
            res["findings"].append({
                "class": "never called", "path": p, "line": line,
                "severity": MEDIUM, "name": name,
                "cost": "nothing in this repo calls %s, so it is code he pays "
                        "to keep and nothing pays him back" % name})

    # a helper defined in more than one file - only when it is the SAME code.
    # Two modules each having a main() is not a duplicate, it is two scripts.
    bodies = {p: _bodies(text) for p, text in texts.items()}
    for name, where in defined.items():
        if len(where) < 2 or name.startswith("__"):
            continue
        files = sorted({p for p, _, _ in where})
        if len(files) < 2:
            continue
        same = {_norm(bodies.get(p, {}).get(name, "")) for p in files}
        if len(same) != 1 or not next(iter(same)):
            continue                      # same name, different code
        first = where[0]
        res["findings"].append({
            "class": "defined twice", "path": first[0], "line": first[1],
            "severity": MEDIUM, "name": name,
            "cost": "%s is the same function in %s, so a fix to one leaves "
                    "the other broken"
                    % (name, ", ".join(os.path.basename(p) for p in files[:4]))})

    # the per-file checks the file review already knows
    for p, text in texts.items():
        for f in review.review_text(text, p):
            if f["class"] in ("swallowed exception", "test cannot fail",
                              "resource leak", "unhandled path", "race"):
                res["findings"].append(f)

    # a decision nobody recorded
    for p, text in texts.items():
        for i, line in enumerate(text.splitlines(), 1):
            m = _TODO.search(line)
            if not m:
                continue
            what = (m.group(2) or "").strip()[:80] or "no note"
            res["findings"].append({
                "class": "unrecorded decision", "path": p, "line": i,
                "severity": LOW,
                "cost": "a %s here names a decision nobody wrote down (%s), "
                        "so the next person to touch it has to guess"
                        % (m.group(1).upper(), what)})

    seen, uniq = set(), []
    for f in res["findings"]:
        key = (f["class"], os.path.abspath(f["path"]), f["line"])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(f)
    uniq.sort(key=lambda f: (_RANK.get(f["severity"], 9),
                             _CLASS_RANK.get(f["class"], 9), f["path"],
                             f["line"]))
    # THE COUNTS ARE OVER EVERYTHING, the list is what he is shown: a report
    # that says "3 things" and then hides the other 180 is lying by omission.
    res["by_class"] = {}
    for f in uniq:
        res["by_class"][f["class"]] = res["by_class"].get(f["class"], 0) + 1
    res["_all"] = uniq
    res["findings"] = uniq[:MAX_FINDINGS]
    res["total"] = len(uniq)
    res["skipped"] = {k: v for k, v in skipped.items() if v}
    res["text"] = render(res)
    return res


def render(res: dict) -> str:
    n = len(res["findings"])
    lines = ["I swept %d python file%s under %s and found %d thing%s. I "
             "changed nothing."
             % (res["files"], "" if res["files"] == 1 else "s",
                os.path.basename(res["root"].rstrip("/")) or res["root"],
                res.get("total", n), "" if res.get("total", n) == 1 else "s")]
    if res["skipped"]:
        bits = []
        why = {"string": "only referenced by name in a string or a getattr",
               "public": "exported or private by convention",
               "decorated": "decorated, so something else registers them",
               "dunder": "dunder",
               "entry": "entry points (main)",
               "test": "tests"}
        for k, v in sorted(res["skipped"].items()):
            bits.append("%d %s" % (v, why.get(k, k)))
        lines.append("I did not judge " + "; ".join(bits) + ".")
    if not n:
        lines.append("")
        lines.append("Nothing here looks like it would cost you later. That "
                     "is the whole finding.")
        return "\n".join(lines)
    by = res.get("by_class") or {}
    if by:
        lines.append("")
        lines.append("By kind: " + ", ".join(
            "%s %d" % (k, v) for k, v in
            sorted(by.items(), key=lambda kv: _CLASS_RANK.get(kv[0], 9))) + ".")
    lines.append("")
    lines.append("Worst first:")
    everything = res.get("_all") or res["findings"]
    shown = set()
    for f in everything[:5]:
        shown.add(f["class"])
        lines.append("")
        lines.append("%s - %s:%d - %s"
                     % (f["severity"].upper(), os.path.basename(f["path"]),
                        f["line"], f["class"]))
        lines.append("  " + f["cost"])
    # one example of each kind the top five did not reach
    for f in everything[5:]:
        if f["class"] in shown:
            continue
        shown.add(f["class"])
        lines.append("")
        lines.append("%s - %s:%d - %s"
                     % (f["severity"].upper(), os.path.basename(f["path"]),
                        f["line"], f["class"]))
        lines.append("  " + f["cost"])
    total = res.get("total", n)
    if total > len(shown):
        lines.append("")
        lines.append("... and %d more in these kinds." % (total - len(shown)))
    return "\n".join(lines)
