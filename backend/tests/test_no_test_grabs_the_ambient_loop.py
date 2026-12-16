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
loop - and this guard is what stops the shape coming back: no test file may call
asyncio.get_event_loop(). Inside a coroutine the right call is
asyncio.get_running_loop(), and outside one it is asyncio.run.
"""

import ast
import pathlib

TESTS = pathlib.Path(__file__).parent


def _ambient_loop_lines(path: pathlib.Path) -> list:
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr == "get_event_loop" \
                and isinstance(f.value, ast.Name) and f.value.id == "asyncio":
            out.append(node.lineno)
    return out


def test_no_test_grabs_the_ambient_event_loop():
    bad = []
    for path in sorted(TESTS.glob("test_*.py")):
        for line in _ambient_loop_lines(path):
            bad.append(f"{path.name}:{line}")
    assert not bad, ("these tests borrow the ambient loop and will fail "
                     "depending on which file ran first: " + ", ".join(bad))
