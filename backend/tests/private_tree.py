"""A private copy of the backend in a git repo of its own, for the tests that
run scripts/canfail.py.

THOSE TESTS USED TO MUTATE THE REAL stick/agent.py (12-23). canfail writes an
entry's mutation into the product file and puts it back afterwards; run under
four parallel workers, every other test that read or imported agent.py in that
window saw a truncated or mutated file. Main's CI showed it as
"inspect.getsource ... could not get source code" for Stick._schedule_loop,
among others. The copy keeps the mutation where only the test that made it
can see it."""
import os
import shutil
import subprocess

REAL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # backend/

_SKIP = shutil.ignore_patterns("__pycache__", ".pytest_cache", "venv",
                               ".venv", "junit.xml", "*.pyc", "build",
                               "node_modules")


def make(where) -> tuple:
    """(root, backend): root is a fresh git repo whose backend/ is a copy of
    this backend as it is on disk now, committed."""
    root = os.path.join(str(where), "repo")
    backend = os.path.join(root, "backend")
    shutil.copytree(REAL, backend, ignore=_SKIP, symlinks=True)
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    for args in (["init", "-q"], ["add", "-A"],
                 ["commit", "-q", "-m", "snapshot", "--no-gpg-sign"]):
        subprocess.run(["git", "-C", root] + args, check=True, env=env,
                       capture_output=True, timeout=120)
    return root, backend
