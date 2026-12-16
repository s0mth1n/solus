"""No module defines one name twice, and no class does either.

Two definitions of one name is silent: source order decides, the later one
wins, and the earlier one stays in the file looking alive. That is how index.py
carried a vector `search` shadowed by a recall `search` (so every hybrid call
raised TypeError and the row was closed on a test that could not pass) and a
document `status` shadowed by a recall `status` (so /docs vectors called the
recall view with a cfg and got AttributeError). Both were found by accident
while proving something else, which is why this walks the tree instead.

A property and its setter are the one intended pair: they share a name on
purpose and Python binds them to one attribute.
"""
import ast
import collections
import os

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(HERE, "..", "solus")


def _modules():
    for root, dirs, files in os.walk(PKG):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in sorted(files):
            if f.endswith(".py"):
                yield os.path.join(root, f)


def _is_setter(fn, owner: str) -> bool:
    """@x.setter on a method whose name is x: the second half of a property."""
    for d in fn.decorator_list:
        if isinstance(d, ast.Attribute) and d.attr == "setter" \
                and getattr(d.value, "id", "") == fn.name:
            return True
    return False


def _is_property(fn) -> bool:
    for d in fn.decorator_list:
        if isinstance(d, ast.Name) and d.id in ("property", "cached_property"):
            return True
        if isinstance(d, ast.Attribute) and d.attr in ("setter", "getter"):
            return True
    return False


def _dupes(path: str):
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src, filename=path)
    out = []
    module_names = collections.Counter()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            module_names[node.name] += 1
    for name, n in module_names.items():
        if n > 1:
            out.append((os.path.relpath(path, os.path.join(HERE, "..")),
                        "module", name, n))
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        seen = collections.defaultdict(list)
        for sub in node.body:
            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                seen[sub.name].append(sub)
        for name, defs in seen.items():
            if len(defs) == 1:
                continue
            # one property and one setter for it is the intended pair
            props = [d for d in defs if _is_property(d)]
            setters = [d for d in defs if _is_setter(d, node.name)]
            if len(defs) == 2 and props and setters:
                continue
            out.append((os.path.relpath(path, os.path.join(HERE, "..")),
                        node.name, name, len(defs)))
    return out


def test_no_module_or_class_defines_one_name_twice():
    hits = []
    for path in _modules():
        hits.extend(_dupes(path))
    assert not hits, (
        "these names are defined more than once, so the last definition wins "
        "and the others are dead code that still looks alive: "
        + "; ".join(f"{p} {owner}.{name} x{n}" for p, owner, name, n in hits)
        + ". Rename the one that lost, or delete it if it was a leftover, so "
          "the reachable function is the one the reader sees.")
