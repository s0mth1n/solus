"""A killed run's journal puts the file back even when the tree has moved on.

Observed 12-19: a canfail mutation was left in `backend/stick/agent.py` at
15:43 and stayed there for hours. The journal was there; the recovery refused
it - "the journal is from a different commit" - because work had landed while
the mutation sat in the working copy. Every run after that refused to measure
anything ("already modified"), which is loud and correct, and nothing put the
file back: the mutation survived until somebody ran `git checkout` by hand,
and everything measured in between described a tree that was not the code.

The refusal was written so a leftover could never rewrite a NEWER tree. It can
tell that case from this one: if the bytes on disk are still exactly the
mutation the journal wrote, nobody has touched the file, so the tree's own
version is what belongs there and there is no work on disk to discard. A file
holding anything else is left exactly as it is, as before.
"""
import hashlib
import importlib.util
import json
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


def _canfail():
    spec = importlib.util.spec_from_file_location("canfail_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _git(*args):
    return subprocess.run(["git", "-C", ROOT] + list(args),
                          capture_output=True, text=True)


def _have_git():
    return _git("rev-parse", "--is-inside-work-tree").returncode == 0


def _dirty(path):
    return _git("status", "--porcelain", "--",
                os.path.relpath(path, ROOT)).stdout.strip()


def _run(extra_env=None, only=ONE):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env.update(extra_env or {})
    return subprocess.run([sys.executable, SCRIPT, "--only", only],
                          cwd=HERE, capture_output=True, text=True, env=env,
                          timeout=180)


def _journal(target, before, mutated, commit):
    """Write the entry a killed run would have left, against `commit`."""
    mod = _canfail()
    os.makedirs(mod._journal_dir(), exist_ok=True)
    name = hashlib.sha1(os.path.abspath(target).encode("utf-8")).hexdigest()
    full = os.path.join(mod._journal_dir(), name + ".json")
    with open(full, "w", encoding="utf-8") as f:
        json.dump({"path": os.path.abspath(target), "src": before,
                   "commit": commit, "src_sha": mod._sha(before),
                   "mut_sha": mod._sha(mutated)}, f)
    return full


@pytest.mark.skipif(not _have_git(), reason="not a git checkout")
def test_a_journal_from_another_commit_puts_the_file_back():
    """The shape that left the mutation in agent.py for hours."""
    before = open(TARGET, encoding="utf-8").read()
    assert not _dirty(TARGET), "the target is dirty before the test starts"
    mutated = before + "\n# a mutation that outlived its run\n"
    with open(TARGET, "w", encoding="utf-8") as f:
        f.write(mutated)
    entry = _journal(TARGET, before, mutated, "f" * 40)   # a commit not here
    try:
        proc = _run()
        assert "put back from git" in proc.stderr, proc.stderr
        assert open(TARGET, encoding="utf-8").read() == before, \
            "the journal did not put the file back"
        assert not _dirty(TARGET), _dirty(TARGET)
        assert not os.path.exists(entry), "the journal entry was left behind"
        assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    finally:
        if os.path.exists(entry):
            os.unlink(entry)
        with open(TARGET, "w", encoding="utf-8") as f:
            f.write(before)


@pytest.mark.skipif(not _have_git(), reason="not a git checkout")
def test_a_journal_from_another_commit_never_overwrites_another_edit():
    """The safety the refusal was for: a file holding anything but this
    journal's own mutation is somebody's work and is left alone."""
    before = open(TARGET, encoding="utf-8").read()
    mutated = before + "\n# the mutation the journal wrote\n"
    other = before + "\n# somebody else's work in progress\n"
    with open(TARGET, "w", encoding="utf-8") as f:
        f.write(other)
    entry = _journal(TARGET, before, mutated, "f" * 40)
    try:
        proc = _run()
        assert "REFUSED to restore" in proc.stderr, proc.stderr
        assert open(TARGET, encoding="utf-8").read() == other, \
            "the journal wrote over an edit it did not make"
        assert proc.returncode == 2, (proc.returncode, proc.stdout, proc.stderr)
        assert "could not be failed" not in proc.stdout, (
            "it measured a tree it had already said it could not identify")
    finally:
        if os.path.exists(entry):
            os.unlink(entry)
        for leftover in (entry[:-5] + ".refused",):
            if os.path.exists(leftover):
                os.unlink(leftover)
        with open(TARGET, "w", encoding="utf-8") as f:
            f.write(before)
