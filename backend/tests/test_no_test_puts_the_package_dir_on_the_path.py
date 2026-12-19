"""No test puts the package directory itself on sys.path (#266).

`backend/solus` on `sys.path` makes every module in the package importable as a
top-level module, for the rest of the session and in every xdist worker:
`solus/secrets.py` answers `import secrets`, `solus/mcp.py` answers `import mcp`.
That is how twelve worker children died at start with "its process died
mid-run" - a child doing `import secrets` got the project file and an
ImportError about a relative import with no known parent - and how
`pytest.importorskip("mcp")` found a module of ours instead of the SDK.

The line that did it was one `sys.path.insert` in one test file. This checks
the shape, not the file.

**It resolves the expression rather than matching spellings.** The first
version of this guard recognised `'..'` plus `'solus'` and `parents[1]` plus
`'solus'`, so `os.path.join(BACKEND, "solus")` and an f-string walked past it -
and a guard that passes on the shapes it does not understand is the defect it
exists to prevent. So the argument is folded to a path where it is constant
(strings, `os.path.join`, `/`, f-strings of constants, `__file__` and its
dirname/parents), and an argument that cannot be folded **fails** with a
message asking for an explicit allowance instead of passing silently.
"""
import ast
import os
import pathlib

TESTS = pathlib.Path(__file__).parent
BACKEND = TESTS.parent
PKG_DIR = BACKEND / "solus"

#: Expressions this guard cannot fold, allowed by name and with a reason. A
#: line here is a decision, not a mute: the message a failure prints asks for
#: one, so the next person meets the rule rather than a silence.
UNFOLDABLE_ALLOWED = {}


def _join(*parts):
    out = parts[0] if parts else ""
    for p in parts[1:]:
        out = os.path.join(out, p)
    return out


def _fold(node, file_dir, consts=None, depth=0):
    """The path a sys.path.insert argument names, or None if not constant.

    `__file__` is the test file this call sits in, so every spelling lands on
    an absolute path that can be compared with the package directory. Module
    level constants are followed (`BACKEND = TESTS.parent`), because a guard
    that gave up on the names the suite actually uses would fail closed on
    eighty innocent lines and be turned off.
    """
    consts = consts or {}
    if depth > 8:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        pieces = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                pieces.append(v.value)
                continue
            if isinstance(v, ast.FormattedValue) and not v.format_spec:
                inner = _fold(v.value, file_dir, consts, depth + 1)
                if inner is None:
                    return None
                pieces.append(inner)
                continue
            return None
        return "".join(pieces)
    if isinstance(node, ast.Name):
        if node.id == "__file__":
            return str(file_dir / "test_file.py")
        if node.id in consts:
            return _fold(consts[node.id], file_dir, consts, depth + 1)
        return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Add)):
        left = _fold(node.left, file_dir, consts, depth + 1)
        right = _fold(node.right, file_dir, consts, depth + 1)
        if left is None or right is None:
            return None
        # `p / "solus"` and `p + "/solus"` are the same path spelled two ways
        return _join(left, right) if isinstance(node.op, ast.Div) else left + right
    if isinstance(node, ast.Call):
        name = ast.unparse(node.func)
        args = [_fold(a, file_dir, consts, depth + 1) for a in node.args]
        if any(a is None for a in args):
            return None
        if name in ("os.path.join", "path.join", "join"):
            return _join(*args)
        if name in ("os.path.abspath", "os.path.normpath", "str"):
            return os.path.normpath(args[0]) if args else None
        if name in ("os.path.dirname", "dirname"):
            return os.path.dirname(args[0]) if args else None
        if name in ("Path", "pathlib.Path", "PurePath", "pathlib.PurePath"):
            return args[0] if args else None
        if isinstance(node.func, ast.Attribute) \
                and node.func.attr in ("resolve", "absolute", "expanduser"):
            return _fold(node.func.value, file_dir, consts, depth + 1)
        return None
    if isinstance(node, ast.Attribute):
        # Path(__file__).parent / .parents[n]
        if node.attr == "parent":
            base = _fold(node.value, file_dir, consts, depth + 1)
            return os.path.dirname(base) if base else None
        return None
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) \
            and node.value.attr == "parents":
        base = _fold(node.value.value, file_dir, consts, depth + 1)
        if base is None:
            return None
        idx = node.slice
        if isinstance(idx, ast.Constant) and isinstance(idx.value, int):
            # parents[0] is the file's own directory, so the first dirname is
            # parents[0] and index n costs n+1 of them
            for _ in range(idx.value + 1):
                base = os.path.dirname(base)
            return base
        return None
    return None


def _is_package_dir(node, file_dir, consts=None):
    """(verdict, folded) where verdict is True/False/None.

    True  - this names backend/solus itself
    False - this names something else, and the guard can say what
    None  - the guard cannot tell, so the caller must fail closed
    """
    folded = _fold(node, file_dir, consts)
    if folded is None:
        return None, None
    return os.path.normpath(folded) == os.path.normpath(str(PKG_DIR)), folded


def _module_constants(tree):
    """Module level `NAME = <expression>` bindings, so a name folds too."""
    consts = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name):
            consts[node.targets[0].id] = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) \
                and node.value is not None:
            consts[node.target.id] = node.value
    return consts


def _inserts(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if not (isinstance(f, ast.Attribute) and f.attr == "insert"):
            continue
        if not isinstance(f.value, ast.Attribute):
            continue
        if ast.unparse(f.value) != "sys.path":
            continue
        if node.args:
            yield node, node.args[-1], _module_constants(tree)


def test_no_test_puts_the_package_directory_on_the_path():
    bad, unfolded = [], []
    for path in sorted(TESTS.glob("*.py")):
        for node, arg, consts in _inserts(path):
            where = "%s:%d" % (path.name, node.lineno)
            verdict, _ = _is_package_dir(arg, path.parent, consts)
            if verdict is True:
                bad.append(where)
            elif verdict is None and where not in UNFOLDABLE_ALLOWED:
                unfolded.append("%s (%s)" % (where, ast.unparse(arg)[:70]))
    assert not bad, (
        "these put the package directory itself on sys.path, so any package "
        "module can shadow a same-named module: " + ", ".join(bad))
    assert not unfolded, (
        "these put an expression on sys.path that this guard cannot fold to a "
        "path, so it cannot tell whether it is the package directory. Write it "
        "as a constant join of __file__, or add the line to "
        "UNFOLDABLE_ALLOWED with a reason: " + ", ".join(unfolded))


def _hits(source, name="test_probe.py"):
    tree = ast.parse(source)
    file_dir = TESTS
    consts = _module_constants(tree)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "insert" and node.args:
            verdict, folded = _is_package_dir(node.args[-1], file_dir, consts)
            out.append(verdict)
    return out


def test_the_check_catches_every_spelling_of_the_same_path():
    """The canfail, and the reason this guard resolves instead of matching.

    Each line below names `backend/solus` by a different spelling. The first
    version of this guard saw only the first two.
    """
    lines = [
        'sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "solus"))',
        'sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "solus"))',
        'sys.path.insert(0, os.path.join(BACKEND, "solus"))',
        'sys.path.insert(0, f"{BACKEND}/solus")',
        'sys.path.insert(0, os.path.dirname(__file__) + "/../solus")',
        'sys.path.insert(0, str(Path(__file__).parent.parent / "solus"))',
    ]
    prelude = ('import os, sys\nfrom pathlib import Path\n'
               'BACKEND = Path(__file__).resolve().parents[1]\n')
    for line in lines:
        assert _hits(prelude + line) == [True], line


def test_the_check_lets_the_package_root_through():
    """backend, not backend/solus, is what `from solus import ...` needs."""
    ok = [
        'sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))',
        'sys.path.insert(0, str(Path(__file__).resolve().parents[1]))',
        'sys.path.insert(0, "/tmp")',
    ]
    prelude = ('import os, sys\nfrom pathlib import Path\n'
               'BACKEND = Path(__file__).resolve().parents[1]\n')
    for line in ok:
        assert _hits(prelude + line) == [False], line


def test_an_expression_it_cannot_fold_is_a_failure_not_a_pass():
    """A guard that passes on what it does not understand is the defect."""
    assert _hits("import sys\nsys.path.insert(0, somewhere_else())\n") == [None]
