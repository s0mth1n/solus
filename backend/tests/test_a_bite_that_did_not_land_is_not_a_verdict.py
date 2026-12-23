"""A mutation the harness did not write is not a verdict about the test.

On 12-19 six mutation runs reported a result on code that had never been
mutated, and the result they reported was "this test cannot fail" - the worst
of the three verdicts to get wrong, because a test that cannot fail is the
finding the whole registry exists to produce, and a fake one is banked as a
real defect in the product's coverage.

There are two ways a bite does not land, and both are pinned here:

- the write does not take: the file on disk is not the text the entry wrote.
  The harness now reads it back before it runs anything, stops the run, and
  names the file. CANFAIL_SELFTEST_NOLAND is the seam: it writes the source
  unchanged, which is exactly what that failure leaves behind.
- the write takes and the interpreter reads something else anyway: a .pyc
  whose recorded size and mtime (in whole seconds) match the file is trusted,
  so a same-size mutation written in the same second is never compiled and the
  test runs against the unmutated module. The source on disk is mutated the
  whole time, so no read-back can see this one - the cache has to be gone
  before the run.
"""
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "scripts"))

import canfail  # noqa: E402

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


def _run(extra_env=None):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env.update(extra_env or {})
    return subprocess.run([sys.executable, SCRIPT, "--only", ONE],
                          cwd=HERE, capture_output=True, text=True, env=env,
                          timeout=180)


def test_a_write_that_did_not_land_stops_the_run_and_names_the_file():
    """The whole point: no verdict is printed for an entry whose mutation is
    not on disk, and the reader is told which file it was."""
    before = open(TARGET, encoding="utf-8").read()
    proc = _run({"CANFAIL_SELFTEST_NOLAND": "1"})
    assert proc.returncode == 4, (proc.returncode, proc.stdout, proc.stderr)
    assert "THE MUTATION DID NOT LAND" in proc.stderr, proc.stderr
    assert "stick/agent.py" in proc.stderr, proc.stderr
    assert "could not be failed" not in proc.stdout, (
        "it printed a summary over a bite that never landed: %r" % proc.stdout)
    assert "cannot_fail" not in proc.stdout, (
        "it blamed the test for the harness's own failed write: %r"
        % proc.stdout)
    assert open(TARGET, encoding="utf-8").read() == before
    assert not _git("status", "--porcelain", "--",
                    os.path.relpath(TARGET, ROOT)).stdout.strip()


def test_the_read_back_names_the_file_and_the_text_it_meant_to_replace(tmp_path):
    mod = tmp_path / "mod.py"
    mod.write_text("x = 1\n")
    try:
        canfail._require_landed(str(mod), "x = 2\n", "x = 1")
    except canfail.NotLanded as e:
        assert str(mod) in str(e), str(e)
        assert "never landed" in str(e), str(e)
    else:
        raise AssertionError("a file that still holds the old text passed the "
                             "read-back")


def test_the_read_back_accepts_the_text_it_wrote(tmp_path):
    mod = tmp_path / "mod.py"
    mod.write_text("x = 2\n")
    canfail._require_landed(str(mod), "x = 2\n", "x = 1")


def test_the_bytecode_beside_a_mutated_file_is_gone_before_the_test_runs(
        tmp_path, monkeypatch):
    """The second way a bite does not land, and the one a read-back cannot see.

    A same-size mutation inside the second the cache was written leaves a .pyc
    Python still trusts, so the test imports the unmutated module while the
    source on disk is mutated. This asserts the cache is gone at the moment the
    test runs, both times it runs.
    """
    mod = tmp_path / "mod.py"
    mod.write_text("x = 1\n")
    test = tmp_path / "test_x.py"
    test.write_text("def test_ok():\n    assert True\n")
    cache = tmp_path / "__pycache__"
    cache.mkdir()
    (cache / "mod.cpython-310.pyc").write_bytes(b"stale bytecode")

    seen = []
    codes = [1, 0]          # red under the mutation, green on the clean tree

    def fake_pytest(_test, _root=""):
        seen.append(cache.exists())
        return codes.pop(0)

    monkeypatch.setattr(canfail, "_pytest", fake_pytest)
    got = canfail.run_entry({"name": "stale cache", "file": str(mod),
                             "find": "x = 1", "replace": "x = 2",
                             "test": "%s::test_ok" % test}, str(tmp_path))
    assert got["verdict"] == "caught", got
    assert seen == [False, False], (
        "the cache was still there when the test ran: %r" % (seen,))
    assert mod.read_text() == "x = 1\n"
