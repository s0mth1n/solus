"""A call to a name nothing defines, in a tree that merged cleanly.

WHY THIS EXISTS. Two merges on 12-17 were text-clean and broken. Git had no
conflict to show, and the merged tree called a function that existed in
neither parent: `tools.front_door_names` after the door was replaced by
`front_call_allowed`, and the same class of break in the tool-offered work
before it. `compileall` does not see either, because the call sits in a
branch no test reaches - it is a NameError waiting for the one input that
takes that path.

    python3 scripts/dangling_names.py backend/stick

Exit 0 when nothing dangles, 1 when a module attribute does, 2 when there
is no Python under the path to read - a check that walked nothing is not a
clean tree, and "nothing dangles" about a path that is not there is the one
answer nobody investigates.

THE HARD ARM. `mod.attr`, where `mod` is bound by `from . import mod` in that
file and `attr` is neither a module-level name of that module nor defined
anywhere else in the tree. Resolution is per file, not per tree, so a helper
that moved to another module still resolves through the import that moved
it, and a local variable that happens to share a module's name (`words`, a
list, beside `words.py`) is not mistaken for the module.

THE ADVISORY ARM, and why it does not fail the build. `self.attr`, where no
class body, module scope, setattr string or class method in the tree defines
it. It reports seven findings on every tree measured on 12-17 - the same
seven on five different heads - and every one is an attribute set on a base
class in another module (a reportlab subclass's `self.cell`, a mixin's
`self._rate_of`). Resolving those is inheritance resolution, which is a type
checker's job. Do not spend a night chasing them; they are printed so a real
one is visible next to them, not so they can be driven to zero.

WHAT IT DOES NOT CATCH, said plainly: a name resolved through getattr or
setattr, a name built at runtime, a keyword argument that no signature
accepts, a call with the wrong arity, and anything in the advisory arm. It is
a check for one class of merge break, not an analyser.
"""
from __future__ import annotations

import ast
import os
import sys

SKIP_ATTRS = {"__file__", "__name__", "__doc__", "__all__", "__dict__",
              "__class__", "__module__"}


def _files(root: str) -> list:
    out = []
    for dirpath, _dirs, files in os.walk(root):
        for fn in sorted(files):
            if fn.endswith(".py"):
                out.append(os.path.join(dirpath, fn))
    return out


def _scope_names(body, into: set) -> set:
    """Names a module or class body binds."""
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            into.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                for n in ast.walk(t):
                    if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                        into.add(n.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                into.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, (ast.If, ast.Try)):
            for sub in ("body", "orelse", "finalbody", "handlers"):
                for p in (getattr(node, sub, None) or []):
                    if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef,
                                      ast.ClassDef)):
                        into.add(p.name)
                    elif isinstance(p, (ast.Assign, ast.AnnAssign)):
                        tg = p.targets if isinstance(p, ast.Assign) else [p.target]
                        for t in tg:
                            for n in ast.walk(t):
                                if isinstance(n, ast.Name):
                                    into.add(n.id)
    return into


def _module_aliases(tree) -> dict:
    """alias -> module stem, for this package's own modules.

    Only `from . import x` binds a module. `from .words import words` binds a
    member that may share its module's name, and treating that as the module
    is how a list called `words` was read as `words.py`.
    """
    got = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level and not node.module:
            for a in node.names:
                if a.name != "*":
                    got[(a.asname or a.name)] = a.name
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.startswith("stick."):
                    got[(a.asname or a.name.split(".")[-1])] = a.name.split(".")[-1]
    return got


def check(root: str):
    """(dangling, advisory). The first fails a build; the second is printed."""
    files = _files(root)
    trees, module_names = {}, {}
    for f in files:
        src = open(f, encoding="utf-8", errors="replace").read()
        try:
            t = ast.parse(src, f)
        except SyntaxError as e:
            print(f"SYNTAX {f}:{e.lineno}: {e.msg}", file=sys.stderr)
            continue
        trees[f] = t
        module_names[os.path.splitext(os.path.basename(f))[0]] = \
            _scope_names(t.body, set())

    tree_wide = set()
    for names in module_names.values():
        tree_wide |= names
    for t in trees.values():
        for node in ast.walk(t):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                tree_wide.add(node.value)        # setattr / getattr by name
            elif isinstance(node, ast.ClassDef):
                tree_wide |= _scope_names(node.body, set())

    dangling, advisory = [], []
    for f, t in trees.items():
        aliases = _module_aliases(t)
        # an alias that is rebound in the same file (`_t` as a loop variable
        # beside `from . import tools as _t`) is not the module at that point,
        # and guessing which use is which is a scope analysis, not this check
        rebound = {n.id for n in ast.walk(t)
                   if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        aliases = {k: v for k, v in aliases.items() if k not in rebound}
        file_scope = set(module_names.get(
            os.path.splitext(os.path.basename(f))[0], ()))
        class_names = set()
        for node in ast.walk(t):
            if isinstance(node, ast.ClassDef):
                class_names |= _scope_names(node.body, set())
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Attribute) and isinstance(sub.ctx, ast.Store) \
                            and isinstance(sub.value, ast.Name) and sub.value.id == "self":
                        class_names.add(sub.attr)     # born in a method
        for node in ast.walk(t):
            if not isinstance(node, ast.Attribute) or node.attr in SKIP_ATTRS:
                continue
            base = node.value
            if isinstance(base, ast.Name) and base.id in aliases:
                mod = aliases[base.id]
                if (mod in module_names and node.attr not in module_names[mod]
                        and node.attr not in tree_wide):
                    dangling.append((f, node.lineno, f"{base.id}.{node.attr}",
                                     f"{mod}.py has no {node.attr}"))
            elif isinstance(base, ast.Name) and base.id == "self":
                if (node.attr not in class_names and node.attr not in file_scope
                        and node.attr not in tree_wide):
                    advisory.append((f, node.lineno, f"self.{node.attr}",
                                     "no class body or module scope defines it"))
    return dangling, advisory


COULD_NOT_CHECK = 2


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    root = argv[0] if argv else "backend/stick"
    # A CHECK THAT WALKED NOTHING IS NOT A CLEAN TREE (12-20). os.walk on a
    # path that is not there yields nothing, and the answer for a tree this
    # check never read was "0 dangling name(s)" and exit 0 - the same shape
    # as a guard that matches nothing and passes. A path with no Python under
    # it cannot answer the question, so it says so, and 2 is neither a pass
    # nor a finding.
    if not _files(root):
        print(f"could not check {root}: no Python file under it, so nothing "
              "was read and 'nothing dangles' is not an answer",
              file=sys.stderr)
        return COULD_NOT_CHECK
    dangling, advisory = check(root)
    for f, line, what, why in dangling:
        print(f"DANGLING {f}:{line}: {what}  ({why})")
    for f, line, what, why in advisory:
        print(f"advisory {f}:{line}: {what}  ({why})")
    print(f"{len(dangling)} dangling name(s), {len(advisory)} advisory, in {root}")
    return 1 if dangling else 0


if __name__ == "__main__":
    raise SystemExit(main())
