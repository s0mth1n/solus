"""No test puts the package directory itself on sys.path (#266).

`backend/solus` on `sys.path` makes every module in the package importable as a
top-level module, for the rest of the session and in every xdist worker:
`solus/secrets.py` answers `import secrets`, `solus/mcp.py` answers
`import mcp`. That is how twelve worker children died at start with "its
process died mid-run" - a child doing `import secrets` got the project file and
an ImportError about a relative import with no known parent - and how
`pytest.importorskip("mcp")` found a module of ours instead of the SDK.

The line that did it was one `sys.path.insert` in one test file. This checks
the shape, not the file: any insert whose argument names the package directory
fails here.
"""
import ast
import pathlib

TESTS = pathlib.Path(__file__).parent


def _is_package_dir(node) -> bool:
    """Whether a sys.path.insert argument names backend/solus itself."""
    src = ast.unparse(node).replace('"', "'")
    if "solus" not in src:
        return False
    # the shapes the suite uses: __file__ joined with '..', 'solus'; or
    # Path(__file__).parents[1] / 'solus'
    if "'..'" in src and "'solus'" in src:
        return True
    if "parents[1]" in src and "parents[2]" not in src and "'solus'" in src:
        return True
    return False


def test_no_test_puts_the_package_directory_on_the_path():
    bad = []
    for path in sorted(TESTS.glob("*.py")):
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
            # the path is the LAST argument: sys.path.insert(0, <path>)
            if node.args and _is_package_dir(node.args[-1]):
                bad.append("%s:%d" % (path.name, node.lineno))
    assert not bad, (
        "these put the package directory itself on sys.path, so any package "
        "module can shadow a same-named module: " + ", ".join(bad))


def test_the_check_would_catch_the_line_that_did_it():
    """The canfail: the shape that was in the tree must be recognised."""
    line = ('import os, sys\n'
            'sys.path.insert(0, os.path.join(os.path.dirname(__file__), '
            '"..", "solus"))\n')
    tree = ast.parse(line)
    hits = [n for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute) and n.func.attr == "insert"
            and n.args and _is_package_dir(n.args[-1])]
    assert hits, "the guard does not recognise the line it exists for"
