"""canfail must not be able to leave the tree mutated.

A finally does not run on SIGKILL, and `timeout` sends SIGTERM - so a run
killed between the write and the restore leaves a product file carrying an
entry's own mutation, and the NEXT run then measures a tree that is not the
code. That happened on 12-17: a live pin was reported stale because the tree
was still mutated from the run before. The fix is structural, so these tests
kill a run and look at the tree rather than trusting the finally.

The seam is CANFAIL_SELFTEST_KILL: the script kills itself with SIGTERM right
after the mutation reaches disk, which is exactly the window that used to leak.
"""
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # backend/
ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(HERE, "scripts", "canfail.py")
TARGET = os.path.join(HERE, "stick", "agent.py")
ONE = "the first line loses its hard cap"          # a fast entry, one line


@pytest.fixture(autouse=True, scope="module")
def _private_tree(tmp_path_factory):
    """Mutate a private copy, never the tree the other workers are reading
    (tests/private_tree.py says why)."""
    global HERE, ROOT, SCRIPT, TARGET
    import private_tree
    old = (HERE, ROOT, SCRIPT, TARGET)
    ROOT, HERE = private_tree.make(tmp_path_factory.mktemp("tree"))
    SCRIPT = os.path.join(HERE, "scripts", "canfail.py")
    TARGET = os.path.join(HERE, "stick", "agent.py")
    yield
    HERE, ROOT, SCRIPT, TARGET = old


def _git(*args):
    return subprocess.run(["git", "-C", ROOT] + list(args),
                          capture_output=True, text=True)


def _have_git():
    return _git("rev-parse", "--is-inside-work-tree").returncode == 0


def _dirty(path):
    rel = os.path.relpath(path, ROOT)
    return _git("status", "--porcelain", "--", rel).stdout.strip()


def _run(extra_env=None, only=ONE):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env.update(extra_env or {})
    return subprocess.run([sys.executable, SCRIPT, "--only", only],
                          cwd=HERE, capture_output=True, text=True, env=env,
                          timeout=180)


@pytest.mark.skipif(not _have_git(), reason="not a git checkout")
def test_a_run_killed_after_the_mutation_leaves_the_tree_clean():
    before = open(TARGET, encoding="utf-8").read()
    assert not _dirty(TARGET), "the target is dirty before the test starts"
    proc = _run({"CANFAIL_SELFTEST_KILL": "1"})
    assert proc.returncode == 3, (proc.returncode, proc.stdout, proc.stderr)
    assert "restored" in proc.stderr, proc.stderr
    assert open(TARGET, encoding="utf-8").read() == before, \
        "the killed run left the file mutated"
    assert not _dirty(TARGET), _dirty(TARGET)


@pytest.mark.skipif(not _have_git(), reason="not a git checkout")
def test_a_dirty_target_is_refused_rather_than_measured():
    before = open(TARGET, encoding="utf-8").read()
    try:
        with open(TARGET, "a", encoding="utf-8") as f:
            f.write("\n# a change nobody restored\n")
        proc = _run()
        assert proc.returncode == 2, (proc.returncode, proc.stdout, proc.stderr)
        assert "refusing to run" in proc.stderr, proc.stderr
        assert "could not be failed" not in proc.stdout, (
            "it measured a tree it had already said it could not identify")
    finally:
        with open(TARGET, "w", encoding="utf-8") as f:
            f.write(before)


@pytest.mark.skipif(not _have_git(), reason="not a git checkout")
def test_an_uninterrupted_run_still_gives_its_verdict():
    proc = _run()
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    assert "1 entries, 0 could not be failed" in proc.stdout, proc.stdout
    assert "tree clean" in proc.stdout, proc.stdout
    assert not _dirty(TARGET), _dirty(TARGET)


@pytest.mark.skipif(not _have_git(), reason="not a git checkout")
def test_a_sigkilled_run_is_recovered_from_the_journal():
    """The one case no handler can catch: SIGKILL takes the process group, so
    a killed bash call leaves the mutation behind. The journal is the only
    shape that survives it, and the next run must put the file back and say so
    before it measures anything."""
    before = open(TARGET, encoding="utf-8").read()
    assert not _dirty(TARGET), "the target is dirty before the test starts"
    killed = _run({"CANFAIL_SELFTEST_KILL": "9"})
    assert killed.returncode == -9, (killed.returncode, killed.stdout,
                                     killed.stderr)
    assert open(TARGET, encoding="utf-8").read() != before, \
        "the killed run did not leave the mutation it was meant to leave"
    again = _run()
    assert again.returncode == 0, (again.returncode, again.stdout,
                                   again.stderr)
    assert "A PREVIOUS RUN WAS KILLED" in again.stderr, again.stderr
    assert open(TARGET, encoding="utf-8").read() == before, \
        "the journal did not put the file back"
    assert not _dirty(TARGET), _dirty(TARGET)
