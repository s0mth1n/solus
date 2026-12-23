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
every attribute that method reads on itself, plus - one hop - every
attribute read by a method it calls on itself that the stub does not
define itself. It is a shape check, not a behaviour check: it fails when
the object and its stand-in drift apart, which is what nobody could see
before.

Two limits, said plainly so nobody reads it as complete coverage:

- one hop, not a call graph. A method two calls deep is not walked, so a
  drift that only shows up there is still invisible.
- it compares attribute NAMES, not what they return. A stub that provides
  a method returning the wrong shape is not this check's business.

The case that motivated it, test_rows.py's _Agent, is a direct read: the
guard calls self._local_now() in its own body, so the direct scan catches
it. The hop exists for the next one, which will not be direct.
"""
import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "stick"
TESTS = ROOT / "tests"


def _real_methods():
    """method name -> (attributes read on self, methods called on self).

    Only direct reads: the one-hop expansion happens per stub in
    _needed(), because a stub that defines a method itself does not run
    the real one and must not inherit its requirements.
    """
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
                reads, calls = set(), set()
                for n in ast.walk(fn):
                    if not isinstance(n, ast.Attribute) \
                            or not isinstance(n.value, ast.Name) \
                            or n.value.id != "self":
                        continue
                    reads.add(n.attr)
                    if isinstance(n.ctx, ast.Load) and any(
                            isinstance(c, ast.Call) and c.func is n
                            for c in ast.walk(fn)):
                        calls.add(n.attr)
                got = out.setdefault(fn.name, (set(), set()))
                got[0].update(reads)
                got[1].update(calls)
    return out


def _needed(real, entry, attrs):
    """What a stub standing in for entry() must provide: the method's own
    reads, plus one hop into any method it calls that the stub does not
    define itself (a stub's own version is the one that runs)."""
    if entry not in real:
        return set()
    reads, calls = real[entry]
    # A DUNDER IS NOT AN ATTRIBUTE A STUB CAN BE MISSING (12-17): every
    # instance has __dict__ and __class__, so requiring a hand-built stub to
    # declare them flagged a Shim that was in fact complete. What the check
    # is for is the state a method reads, which a stub has to provide.
    need = {r for r in reads if not (r.startswith("__") and r.endswith("__"))}
    for m in calls:
        if m in attrs or m not in real:
            continue
        need |= real[m][0]
    return need


def _stub_attrs(cls):
    out = set()
    # SELF.X IN __init__ IS THE STUB PROVIDING IT (12-17): the walk below only
    # saw class-body names, so a stub that sets its state in a constructor
    # looked empty and was reported as missing everything it provides.
    for n in ast.walk(cls):
        if isinstance(n, (ast.Assign, ast.AnnAssign)):
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            for t in targets:
                if (isinstance(t, ast.Attribute)
                        and isinstance(t.value, ast.Name)
                        and t.value.id == "self"):
                    out.add(t.attr)
    for b in cls.body:
        if isinstance(b, ast.Assign):
            out.update(t.id for t in b.targets if isinstance(t, ast.Name))
        elif isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.add(b.name)
        elif isinstance(b, ast.AnnAssign) and isinstance(b.target, ast.Name):
            out.add(b.target.id)
    return out


def _module_functions():
    """module name -> its top-level function names.

    A MODULE FUNCTION IS NOT A METHOD (12-19): vault.search(store, query)
    takes a store stub as its first argument, and the walk below matched the
    name "search" to mail's, search's and appapi's search METHODS and asked
    the stub for an IMAP connection. A call spelled module.fn(...) where that
    module defines fn at the top level stands in for no method at all.
    """
    out = {}
    for path in sorted(SRC.glob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        out[path.stem] = {n.name for n in tree.body if isinstance(
            n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    return out


def _gaps():
    real = _real_methods()
    modfns = _module_functions()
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
                    f = n.func
                    if (isinstance(f, ast.Attribute)
                            and isinstance(f.value, ast.Name)
                            and callee in modfns.get(f.value.id, ())):
                        continue
                    missing = sorted(_needed(real, callee, attrs) - attrs)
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
