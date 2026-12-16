"""A test never borrows the process's ambient event loop.

On Python 3.10 asyncio.run() sets the policy's current loop to None when it
exits, and get_event_loop() then raises "There is no current event loop in
thread 'MainThread'" instead of making one. So a test that grabs the ambient
loop passes alone and fails when a file that used asyncio.run() ran before it in
the same process: test_watch failed eight tests when test_health came first and
passed on its own (main 12-16). The environment was part of the answer, which is
the same defect as a test that depends on the wall clock.

test_code_exec had already met this and fixed its own helper with that reason in
a comment. The fix in test_watch is the same - asyncio.run, which makes its own
loop - and this guard is what stops the shape coming back.

TWO WAYS ROUND THE FIRST VERSION OF THIS GUARD, both closed here rather than
left for the next person:

  * it matched only the attribute call, asyncio.get_event_loop(). A
    "from asyncio import get_event_loop" and a bare call stayed green, which is
    exactly how the bug comes back while the guard smiles. The import is now
    tracked, so a bare call is caught too.
  * it globbed tests/*.py and not recursively. Nothing is missed today because
    there are no test files in subdirectories, and the first one that appears
    would have been unguarded with nobody remembering why.

Inside a coroutine the right call is asyncio.get_running_loop(); outside one it
is asyncio.run.
"""

import ast
import pathlib

TESTS = pathlib.Path(__file__).parent


def _imports_the_ambient_getter(tree) -> set:
    """Names bound to asyncio.get_event_loop by a from-import."""
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "asyncio":
            for alias in node.names:
                if alias.name == "get_event_loop":
                    out.add(alias.asname or alias.name)
    return out


def _ambient_loop_lines(path: pathlib.Path) -> list:
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    bare = _imports_the_ambient_getter(tree)
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr == "get_event_loop" \
                and isinstance(f.value, ast.Name) and f.value.id == "asyncio":
            out.append(node.lineno)
        elif isinstance(f, ast.Name) and f.id in bare:
            out.append(node.lineno)
    return out


def test_no_test_grabs_the_ambient_event_loop():
    bad = []
    for path in sorted(TESTS.rglob("test_*.py")):
        for line in _ambient_loop_lines(path):
            rel = path.relative_to(TESTS.parent)
            bad.append(f"{rel}:{line}")
    assert not bad, ("these tests borrow the ambient loop and will fail "
                     "depending on which file ran first: " + ", ".join(bad))
