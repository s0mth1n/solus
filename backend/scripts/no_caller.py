"""A function or method nothing calls, in a tree that says the feature is built.

WHY THIS EXISTS. Three bugs in a row had one shape. `hooks.start`,
`_heartbeat_once` and `_take_settled_obligation` were each written, each
looked present in review, and each was called by nobody - so the feature they
carried did not exist, while the code, the docstring and the issue all said it
did. A missing call is invisible to every check we had: the module imports,
`compileall` passes, and no test reaches a function nobody calls, because a
test that reached it would be the caller.

    python3 scripts/no_caller.py backend/stick

Exit 0 when every function and method has a caller, 1 when one does not, 2
when there is no Python under the path to read or the allowlist itself is
malformed. A path that was never read is not a tree where everything is
called.

WHAT COUNTS AS A CALL. A name is referenced when it appears anywhere in
`backend/` - not only in the module that defines it - as a bare name, as an
attribute (`self._retitle`, `app._owner_hm`), or inside a string literal, so a
tool registered by name, a route table entry and a `getattr` dispatch all
count. Tests count: a helper called only by a test has a caller, and deleting
it would red that test.

WHAT IT DOES NOT CATCH, said plainly. A reference inside the definition itself
does not count, so a recursive function with no outside caller is still a
find. What it cannot see: a name built at runtime from pieces, a call made
through `eval`, and a function called only by other dead code - this check
finds the first uncalled function in a chain, not the whole chain at once.
It is a check for one class of absence, not an analyser.

THE ALLOWLIST. `scripts/no_caller_allowlist.txt`, one name per line, and every
line carries a reason after `#`:

    main  # entry point: run as a script, called by nothing in the tree

A name in that file is skipped, and a line without a reason is an error rather
than a pass, so the file cannot quietly fill up with names nobody defended.
"""
from __future__ import annotations

import ast
import os
import sys

ALLOWLIST = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "no_caller_allowlist.txt")

#: the third outcome, shared by every check in this tree: not 0 (nothing to
#: report) and not 1 (a finding), but "I could not look".
COULD_NOT_CHECK = 2


def _files(root: str) -> list:
    out = []
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for fn in sorted(files):
            if fn.endswith(".py"):
                out.append(os.path.join(dirpath, fn))
    return out


def _parsed(path: str):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return ast.parse(fh.read(), filename=path)
    except (SyntaxError, UnicodeDecodeError, OSError):
        return None


def _definitions(tree, path: str) -> list:
    """(name, path, first_line, last_line) for every function and method.

    Module-level functions and methods of a module-level class. A function
    defined inside another function is a closure: it is called from the body
    that defines it or nowhere, and its absence is the enclosing function's
    problem, so it is not listed.
    """
    out = []

    def add(node):
        out.append((node.name, path, node.lineno,
                    getattr(node, "end_lineno", node.lineno) or node.lineno))

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            add(node)
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    add(sub)
    return out


def _references(tree, path: str, into: dict) -> None:
    """name -> [(path, line)] for every way this file can name something.

    A bare name, an attribute, and a string literal that equals a name. The
    string arm is what keeps `getattr(self, "_x")`, a tool table and a route
    map from reading as no caller at all.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            into.setdefault(node.id, []).append((path, node.lineno))
        elif isinstance(node, ast.Attribute):
            into.setdefault(node.attr, []).append((path, node.lineno))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            into.setdefault(node.value, []).append((path, node.lineno))


def scan(root: str, references_from: str = None, allow: dict = None) -> list:
    """Every function or method under `root` with no reference outside itself.

    `references_from` defaults to the parent of `root`, which is `backend/`:
    a helper called only from the tests is called.
    """
    allow = allow or {}
    root = os.path.abspath(root)
    references_from = os.path.abspath(references_from or os.path.dirname(root))
    refs = {}
    definitions = []
    for path in _files(references_from):
        tree = _parsed(path)
        if tree is None:
            continue
        path = os.path.abspath(path)
        _references(tree, path, refs)
        if path == root or path.startswith(root + os.sep):
            definitions.extend(_definitions(tree, path))
    finds = []
    for name, dpath, first, last in definitions:
        if name.startswith("__") and name.endswith("__"):
            continue
        if name in allow:
            continue
        called = any(not (rpath == dpath and first <= line <= last)
                     for rpath, line in refs.get(name, ()))
        if not called:
            finds.append({"name": name, "file": dpath, "line": first})
    finds.sort(key=lambda f: (f["file"], f["line"]))
    return finds


def load_allowlist(path: str = None) -> dict:
    """name -> reason. A line without a reason raises ValueError."""
    path = path or ALLOWLIST
    if not os.path.exists(path):
        return {}
    allow = {}
    with open(path, "r", encoding="utf-8") as fh:
        for n, raw in enumerate(fh, 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            name, sep, reason = line.partition("#")
            name, reason = name.strip(), reason.strip()
            if not name:
                raise ValueError(f"{path}:{n}: no name before the reason")
            if not sep or not reason:
                raise ValueError(
                    f"{path}:{n}: {name} needs a reason after #, so the "
                    "next reader knows why it is allowed to have no caller")
            allow[name] = reason
    return allow


def main(argv: list) -> int:
    root = argv[0] if argv else "backend/stick"
    allow_path = argv[1] if len(argv) > 1 else None
    # A CHECK THAT WALKED NOTHING IS NOT A CLEAN TREE (12-20). The definitions
    # come only from files under `root`, so a path that is not there yields no
    # definitions, no finds and exit 0 - "every function has a caller" about a
    # tree the check never opened.
    if not _files(root):
        print(f"could not check {root}: no Python file under it, so nothing "
              "was read and 'every function has a caller' is not an answer",
              file=sys.stderr)
        return COULD_NOT_CHECK
    try:
        allow = load_allowlist(allow_path)
    except ValueError as exc:
        print(exc)
        return 2
    finds = scan(root, allow=allow)
    for f in finds:
        print(f"{f['file']}:{f['line']}: {f['name']} is defined and never "
              "called")
    if finds:
        print(f"\n{len(finds)} function(s) with no caller. Wire each one into "
              "the path that should call it, delete it, or add it to "
              "scripts/no_caller_allowlist.txt with a reason.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
