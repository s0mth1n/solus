"""Every module-level name is defined once.

A module-level name bound twice is not a duplicate: it is a replacement. The
second definition wins silently, and every function that used the first keeps
running against an object its author never saw. That is how agent.py's job
guard came to cut sentences on the fact splitter's regex (issue #267):
`_CLAUSE_SPLIT` was defined once for the guard and once for the facts, the
second replaced the first at import, and a denial in one sentence covered
every claim after it. Nothing in a diff shows it. The module imports cleanly,
every test around it passes, and the name is simply the other one now.

    cd backend && python3 scripts/unique_names.py        (or with paths)

Exits 1 and names every file, name and line when a module binds a name twice.

ONLY DIRECT MODULE-LEVEL STATEMENTS COUNT. A name defined in two branches of
an `if` or a `try` is a platform fallback ("try: import x / except
ImportError: x = None"), not a shadow, and flagging it would train everyone to
ignore this check. Imports are not counted either: importing a module twice is
not a claim about which object a reader gets.
"""
import argparse
import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
PRODUCT = os.path.join(ROOT, "backend")


def bound_names(node) -> list:
    """The module-level names one direct statement binds."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    return []


def duplicates(path: str) -> dict:
    """{name: [lines]} for every name this module binds more than once."""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read(), path)
    seen: dict = {}
    for node in tree.body:                 # direct statements, not branches
        for name in bound_names(node):
            seen.setdefault(name, []).append(node.lineno)
    return {n: lines for n, lines in seen.items() if len(lines) > 1}


def modules(where: str):
    """Every module under `where` - or `where` itself when it is a file.

    A FILE ARGUMENT IS A FILE TO SCAN, NOT A FOLDER WITH NOTHING IN IT (review
    on #279). Handed main's agent.py, the walk found no folders, scanned no
    modules and printed "no module binds a name twice" with exit 0 - on a file
    that holds the duplicate. A check that scanned nothing looks exactly like a
    check that is not looking.

    TESTS ARE SCANNED TOO (same review). A test module that defines a name
    twice loses the first one silently - a test that never runs - which is the
    same defect in the place that is supposed to catch it.
    """
    if os.path.isfile(where):
        if where.endswith(".py"):
            yield where
        return
    for dirpath, dirnames, filenames in os.walk(where):
        dirnames[:] = sorted(d for d in dirnames
                             if d not in ("__pycache__", ".git",
                                          "node_modules"))
        for fn in sorted(filenames):
            if fn.endswith(".py"):
                yield os.path.join(dirpath, fn)


def count(where: str) -> int:
    """How many modules a scan of `where` would look at."""
    return sum(1 for _ in modules(where))


def scan(where: str = "") -> list:
    """[(path, {name: lines})] for every module under `where` with a repeat."""
    out = []
    for path in modules(where or PRODUCT):
        try:
            got = duplicates(path)
        except SyntaxError as e:
            print("unique_names: cannot parse %s: %s" % (path, e),
                  file=sys.stderr)
            continue
        if got:
            out.append((path, got))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("paths", nargs="*", help="folders to scan (default: backend/)")
    args = ap.parse_args(argv)
    found = []
    looked = 0
    for where in (args.paths or [PRODUCT]):
        if not os.path.exists(where):
            print("unique_names: no such file or folder: %s" % where,
                  file=sys.stderr)
            return 2
        looked += count(where)
        found += scan(where)
    if not looked:
        # A CHECK THAT COVERS NOTHING IS NOT A CLEAN TREE (review on #279)
        print("unique_names: scanned no modules under %s - that is not a "
              "clean result, it is no result"
              % ", ".join(args.paths or [PRODUCT]), file=sys.stderr)
        return 2
    for path, dups in found:
        for name, lines in sorted(dups.items()):
            print("%s: %s is defined at lines %s - the last one wins"
                  % (os.path.relpath(path, ROOT), name,
                     ", ".join(str(n) for n in lines)))
    if found:
        print("\n%d module(s) bind a module-level name twice. Give one of them "
              "its own name: the second definition replaces the first, and "
              "everything that used the first now reads something else."
              % len(found))
        return 1
    print("no module binds a module-level name twice")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
