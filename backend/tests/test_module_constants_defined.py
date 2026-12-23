"""A constant inside a docstring is not a constant.

12-17, live box: `NameError: name 'DOWNLOADS_EVERY_S' is not defined`, five
times, then `loop_stuck`. The constant had been pasted three lines into
agent.py's module docstring, so it was never bound; the downloads sweep died
on every tick and the whole suite stayed green, because no test starts that
loop and an import cannot fail on a name that is only read at runtime.

Two guards: the cadence is a real module attribute, and no module keeps an
ALL_CAPS assignment inside its docstring, where nothing can see it.
"""
import ast
import os
import re

import stick.agent as agent

HERE = os.path.dirname(os.path.abspath(agent.__file__))
_ASSIGN = re.compile(r"^\s*([A-Z][A-Z0-9_]{2,})\s*(?::[^=]+)?=", re.M)


def _sources():
    for name in sorted(os.listdir(HERE)):
        if name.endswith(".py"):
            yield os.path.join(HERE, name)


def test_the_downloads_cadence_is_a_module_constant():
    assert isinstance(agent.DOWNLOADS_EVERY_S, (int, float))
    assert agent.DOWNLOADS_EVERY_S > 0


def test_no_constant_is_swallowed_by_a_docstring():
    bad = []
    for path in _sources():
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), path)
        doc = ast.get_docstring(tree, clean=False)
        if not doc:
            continue
        for m in _ASSIGN.finditer(doc):
            bad.append(f"{os.path.basename(path)}: {m.group(1)}")
    assert bad == [], ("a constant inside a module docstring is never bound: "
                       + ", ".join(bad))


def test_every_constant_a_module_uses_is_bound_at_module_scope():
    """The same defect one step out: a name read at runtime that no import
    binds. Only ALL_CAPS names are checked, and only names the module does
    not bind anywhere itself (a local or an import counts as bound)."""
    missing = []
    for path in _sources():
        with open(path, encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src, path)
        bound = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                bound.add(node.id)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                   ast.ClassDef)):
                bound.add(node.name)
            elif isinstance(node, ast.arg):
                bound.add(node.arg)
            elif isinstance(node, ast.alias):
                bound.add((node.asname or node.name).split(".")[0])
        used = {n.id for n in ast.walk(tree)
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
                and n.id.isupper() and len(n.id) > 2}
        for name in sorted(used - bound):
            missing.append(f"{os.path.basename(path)}: {name}")
    assert missing == [], "read but never bound: " + ", ".join(missing)
