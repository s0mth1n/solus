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
            # Path(a, b) joins them, exactly like os.path.join: reading only
            # the first argument folded Path(BACKEND, "solus") to backend and
            # returned False instead of True - a silent pass in the fold
            return _join(*args) if args else None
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


def _paths_on_syspath(node, file_dir, consts):
    """(paths, unfolded) for one expression put on sys.path.

    A constant expression folds to one path. A list, tuple or `[...] + sys.path`
    is every element it adds. Anything else is unfolded, and the caller fails.
    """
    folded = _fold(node, file_dir, consts)
    if folded is not None:
        return [folded], False
    if _is_syspath(node):
        return [], False      # `[...] + sys.path` adds nothing of its own
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, left_missed = _paths_on_syspath(node.left, file_dir, consts)
        right, right_missed = _paths_on_syspath(node.right, file_dir, consts)
        return left + right, left_missed or right_missed
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        vals, unfolded = [], False
        for elt in node.elts:
            v = _fold(elt, file_dir, consts)
            if v is None:
                unfolded = True
            else:
                vals.append(v)
        return vals, unfolded
    return [], True


def _sys_aliases(tree):
    """Every name this file binds sys.path to, by either import form.

    Matching the literal text "sys.path" misses `import sys as _s; _s.path`,
    and matching only that form misses `from sys import path as _p; _p.insert`.
    Both are the same mutation under another name: the binding is the fact, the
    spelling is not. A guard that covers one import form and not the other gets
    read as covering both, which is worse than covering neither.
    """
    modules = {"sys"}
    paths = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name == "sys":
                    modules.add(a.asname or "sys")
        elif isinstance(node, ast.ImportFrom) and node.module == "sys":
            for a in node.names:
                if a.name == "path":
                    paths.add(a.asname or "path")
    return modules, paths


def _is_syspath(node, aliases=None):
    modules, paths = aliases or ({"sys"}, set())
    if isinstance(node, ast.Name):
        return node.id in paths
    return (isinstance(node, ast.Attribute) and node.attr == "path"
            and isinstance(node.value, ast.Name)
            and node.value.id in modules)


def _syspath_mutations(tree):
    """Every way this file puts something on sys.path.

    `insert` is one; `append`, `extend` and `sys.path[0:0] = [...]` do the same
    job, and a guard that knows only the spelling someone happened to write is
    the defect it exists to prevent. So the construct is not the interesting
    part: anything that mutates sys.path is read the same way, and whatever it
    puts there is folded to a path.
    """
    consts = _module_constants(tree)
    aliases = _sys_aliases(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr in (
                    "insert", "append", "extend") and _is_syspath(f.value, aliases):
                if node.args:
                    arg = node.args[-1] if f.attr == "insert" else node.args[0]
                    yield node, arg, consts
            continue
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if _is_syspath(target, aliases):
                    yield node, node.value, consts
                elif isinstance(target, ast.Subscript) and _is_syspath(target.value, aliases):
                    yield node, node.value, consts


def _files_to_check():
    """Every test file, and every conftest.py in the tree.

    A conftest sets up the whole session, so a blind spot there is worse than
    one in a test file - the repo root conftest is checked first for that
    reason. `.venv`, `node_modules` and `.git` are skipped: they are not ours
    to lint and walking them costs more than the guard is worth.
    """
    skip = {".git", ".venv", "venv", "node_modules", "__pycache__", "runs"}
    root_conftest = BACKEND.parent / "conftest.py"
    if root_conftest.exists():
        yield root_conftest
    for dirpath, dirnames, filenames in os.walk(BACKEND):
        dirnames[:] = [d for d in dirnames if d not in skip]
        for name in filenames:
            if name == "conftest.py" or (
                    name.endswith(".py") and "tests" in dirpath):
                yield pathlib.Path(dirpath) / name


def test_no_test_puts_the_package_directory_on_the_path():
    bad, unfolded = [], []
    for path in _files_to_check():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node, arg, consts in _syspath_mutations(tree):
            where = "%s:%d" % (path.name, node.lineno)
            paths, missed = _paths_on_syspath(arg, path.parent, consts)
            if any(os.path.normpath(v) == os.path.normpath(str(PKG_DIR))
                   for v in paths):
                bad.append(where)
            elif missed and where not in UNFOLDABLE_ALLOWED:
                unfolded.append("%s (%s)" % (where, ast.unparse(arg)[:70]))
    assert not bad, (
        "these put the package directory itself on sys.path, so any package "
        "module can shadow a same-named module: " + ", ".join(sorted(set(bad))))
    assert not unfolded, (
        "these put an expression on sys.path that this guard cannot fold to a "
        "path, so it cannot tell whether it is the package directory. Write it "
        "as a constant join of __file__, or add the line to "
        "UNFOLDABLE_ALLOWED with a reason: "
        + ", ".join(sorted(set(unfolded))))


def _hits(source):
    """What the guard decides for each sys.path mutation in `source`:
    True (the package directory), False (something else), None (cannot tell)."""
    tree = ast.parse(source)
    out = []
    for node, arg, consts in _syspath_mutations(tree):
        paths, missed = _paths_on_syspath(arg, TESTS, consts)
        if any(os.path.normpath(v) == os.path.normpath(str(PKG_DIR))
               for v in paths):
            out.append(True)
        elif missed:
            out.append(None)
        else:
            out.append(False)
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
        # the same path by other constructs: the guard reads the mutation, not
        # the spelling
        'sys.path.append(os.path.join(BACKEND, "solus"))',
        'sys.path.extend(["/tmp", os.path.join(BACKEND, "solus")])',
        'sys.path[0:0] = [os.path.join(BACKEND, "solus")]',
        'sys.path = [os.path.join(BACKEND, "solus")] + sys.path',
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


def test_the_fold_joins_every_path_argument_and_refuses_what_it_cannot_read():
    """Unit-level canfail on `_fold` itself, not on a spelling of it.

    `Path(a, b)` joins its arguments like `os.path.join`; reading only the
    first folded `Path(BACKEND, "solus")` to `backend`, which made the verdict
    False rather than True and never reached the fail-closed branch. That is
    the case this pins.
    """
    consts = {"BACKEND": ast.parse('Path(__file__).resolve().parents[1]')
              .body[0].value}
    for src in ('Path(BACKEND, "solus")',
                'os.path.join(BACKEND, "solus")',
                'Path(BACKEND) / "solus"',
                'f"{BACKEND}/solus"'):
        node = ast.parse(src).body[0].value
        folded = _fold(node, TESTS, consts)
        assert folded is not None, src
        assert os.path.normpath(folded) == os.path.normpath(str(PKG_DIR)), \
            (src, folded)
    for src in ("mystery()", "BACKEND / unknown", "SOME_OTHER"):
        node = ast.parse(src).body[0].value
        assert _fold(node, TESTS, consts) is None, src


def test_the_syspath_check_follows_the_binding_not_the_name():
    """`import sys as _s; _s.path.insert(...)` is the same mutation."""
    tree = ast.parse("import sys as _s\n_s.path.insert(0, '/tmp')\n")
    modules, paths = _sys_aliases(tree)
    assert "sys" in modules and "_s" in modules, modules
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    assert _is_syspath(calls[0].func.value, (modules, paths)) is True
    # and the plain name still works
    assert _is_syspath(ast.parse("sys.path").body[0].value) is True
    # something that is not the sys module is not the sys module
    assert _is_syspath(ast.parse("other.path").body[0].value,
                       (modules, paths)) is False


def test_a_from_import_of_path_is_the_same_binding():
    """`from sys import path as _p; _p.insert(...)` is the same mutation as
    `sys.path.insert(...)`, and the guard must not cover one import form and
    not the other."""
    tree = ast.parse("from sys import path as _p\n_p.insert(0, '/tmp')\n")
    modules, paths = _sys_aliases(tree)
    assert "_p" in paths, (modules, paths)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    assert _is_syspath(calls[0].func.value, (modules, paths)) is True
    # and without the alias too
    tree2 = ast.parse("from sys import path\npath.append('/tmp')\n")
    m2, p2 = _sys_aliases(tree2)
    assert "path" in p2, (m2, p2)
    calls2 = [n for n in ast.walk(tree2) if isinstance(n, ast.Call)]
    assert _is_syspath(calls2[0].func.value, (m2, p2)) is True
