"""A worker child never inherits a path that can shadow the stdlib (#252).

Red on main 8bb1faf3, in CI: twelve `test_worker_process` tests failed with
"its process died mid-run", and the child's stderr was

    File ".../backend/stick/agent.py", line 42, in <module>
        import secrets
    File ".../backend/stick/secrets.py", line 30, in <module>
        from . import netpolicy
    ImportError: attempted relative import with no known parent package

`import secrets` had found the package's own `secrets.py`, because the
child's PYTHONPATH was the package root plus the parent's whole sys.path and
pytest puts the package directory on sys.path - ahead of the stdlib, in the
child. Nothing about that is a resource problem, and nothing in the message
says "path".

These two hold the condition rather than the collision: the package
directory never reaches the child, whatever stdlib name the package owns.
"""
import os
import subprocess
import sys

import stick.agent as A

PKG_DIR = os.path.dirname(os.path.abspath(A.__file__))
PKG_ROOT = os.path.dirname(PKG_DIR)


def test_the_child_path_never_carries_the_package_directory():
    path = A._child_pythonpath([PKG_DIR, PKG_ROOT, "/tmp", "", PKG_DIR],
                               PKG_DIR)
    entries = path.split(os.pathsep)
    assert entries[0] == PKG_ROOT
    assert PKG_DIR not in entries
    assert len(entries) == len(set(entries)), entries


def test_a_child_of_a_package_shadowed_parent_imports_cleanly(tmp_path):
    """The parent's sys.path carries the package directory, as it does under
    pytest. The child started from it must still import the package."""
    env = {"PATH": "/usr/bin:/bin",
           "PYTHONPATH": A._child_pythonpath([PKG_DIR] + list(sys.path),
                                             PKG_DIR)}
    out = subprocess.run(
        [sys.executable, "-c", "import stick.agent; import stick.workerd"],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-900:]


def test_a_child_given_the_package_directory_would_have_failed(tmp_path):
    """The negative, so the two above cannot pass by saying nothing: with the
    package directory on the child's path the import really does break, which
    is what twelve CI tests were reporting."""
    env = {"PATH": "/usr/bin:/bin",
           "PYTHONPATH": os.pathsep.join([PKG_DIR, PKG_ROOT])}
    out = subprocess.run(
        [sys.executable, "-c", "import stick.agent"],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode != 0
    assert "attempted relative import" in out.stderr, out.stderr[-600:]
