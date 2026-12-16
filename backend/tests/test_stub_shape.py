"""A stub in this tree stands for a real object, and must keep standing for
it.

The failure this pins: test_rows.py's _Agent had `store` and `trace`, the
code started asking it for `_local_now`, and two tests died with
AttributeError before reaching a single assertion - a broken product on
the surface, an incomplete stub underneath (12-16). Nothing in the tree
noticed, because a stub is only checked by the test that happens to run
into the attribute it is missing.

This walks the test tree for hand-built stubs that are passed as the
first argument to a method of a real class, and asserts each one provides
every attribute that method reads on itself. It is a shape check, not a
behaviour check: it fails when the object and its stand-in drift apart,
which is what nobody could see before.
"""
import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "solus"
TESTS = ROOT / "tests"


def _real_methods():
    """method name -> {attribute names it reads on its first parameter}."""
    out = {}
    for path in sorted(SRC.glob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for cls in [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]:
            for fn in cls.body:
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if not fn.args.args or fn.args.args[0].arg != "self":
                    continue
                reads = set()
                for n in ast.walk(fn):
                    if isinstance(n, ast.Attribute) \
                            and isinstance(n.value, ast.Name) \
                            and n.value.id == "self":
                        reads.add(n.attr)
                out.setdefault(fn.name, set()).update(reads)
    return out


def _stub_attrs(cls):
    out = set()
    for b in cls.body:
        if isinstance(b, ast.Assign):
            out.update(t.id for t in b.targets if isinstance(t, ast.Name))
        elif isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.add(b.name)
        elif isinstance(b, ast.AnnAssign) and isinstance(b.target, ast.Name):
            out.add(b.target.id)
    return out


def _gaps():
    real = _real_methods()
    gaps = []
    for path in sorted(TESTS.glob("*.py")):
        if path.name == pathlib.Path(__file__).name:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            classes = {c.name: c for c in ast.walk(fn)
                       if isinstance(c, ast.ClassDef)}
            if not classes:
                continue
            bound = {}
            for n in ast.walk(fn):
                if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) \
                        and isinstance(n.value.func, ast.Name) \
                        and n.value.func.id in classes:
                    for t in n.targets:
                        if isinstance(t, ast.Name):
                            bound.setdefault(n.value.func.id, set()).add(t.id)
            for name, cls in classes.items():
                attrs = _stub_attrs(cls)
                names = bound.get(name, set())
                for n in ast.walk(fn):
                    if not isinstance(n, ast.Call) or not n.args:
                        continue
                    first = n.args[0]
                    inline = (isinstance(first, ast.Call)
                              and isinstance(first.func, ast.Name)
                              and first.func.id == name)
                    by_var = (isinstance(first, ast.Name)
                              and first.id in names)
                    if not (inline or by_var):
                        continue
                    callee = ast.unparse(n.func).split(".")[-1]
                    if callee not in real:
                        continue
                    missing = sorted(real[callee] - attrs)
                    if missing:
                        gaps.append(
                            f"{path.name}:{cls.lineno} {name} stands in for "
                            f"{callee}() but has no {missing}")
    return gaps


def test_every_stub_provides_what_the_method_it_stands_in_for_reads():
    gaps = _gaps()
    assert not gaps, (
        "hand-built stubs have drifted from the objects they stand for:\n  "
        + "\n  ".join(gaps)
        + "\nGive the stub the attribute (or make it a subclass of the real "
          "class) rather than guarding the production code with getattr.")
