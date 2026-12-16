"""Exactly one umask in each child spawn, and it is the group one.

Two branches each added os.umask to shellrun._limits. They merged cleanly, the
second silently won, and the merged tree wrote 0644 while the tests of both
branches still passed - a second call is invisible in review and decisive at
runtime. So it is a test: one call, the group value, in both spawn points.
"""
import ast
import inspect
import os

from solus import sandbox, shellrun


def _umask_calls(fn):
    tree = ast.parse(inspect.getsource(fn).lstrip())
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "umask":
            arg = node.args[0] if node.args else None
            calls.append(ast.literal_eval(arg) if arg is not None else None)
    return calls


def test_the_shell_child_sets_one_umask_and_it_is_the_group_one():
    assert _umask_calls(shellrun._limits) == [0o007]


def test_the_probe_child_does_not_rely_on_an_inherited_umask():
    """The probe's inside file is chmodded by the probe script itself (0660),
    so there is deliberately no umask here: a handoff that depends on an
    inherited setting is what broke on the box. If one is added later it has
    to be the group value, so this fails rather than passing by accident."""
    found = _umask_calls(sandbox._probe_run)
    assert found in ([], [0o007]), found


def test_the_group_umask_writes_an_artifact_the_group_can_read():
    old = os.umask(0o007)
    path = "/tmp/umask-probe-%d" % os.getpid()
    try:
        with open(path, "w") as f:
            f.write("x")
        mode = os.stat(path).st_mode & 0o777
    finally:
        os.unlink(path)
        os.umask(old)
    assert mode == 0o660, oct(mode)
