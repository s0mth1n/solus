import os
import subprocess

import pytest

from solus import fixbatch as fb
from solus import hygiene


def _git(root, *args, check=True):
    return subprocess.run(["git"] + list(args), cwd=root, capture_output=True,
                          text=True, check=check).stdout


def _repo(tmp_path):
    root = str(tmp_path / "repo")
    os.makedirs(root, exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    return root


def _write(root, name, text):
    p = os.path.join(root, name)
    os.makedirs(os.path.dirname(p) or root, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    return p


def _commit_all(root, msg="base"):
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", msg)


SWALLOW = '''def work(fn):
    try:
        return fn()
    except Exception:
        pass
'''

MAKEDIRS = '''import os


def build(path):
    os.makedirs(path)
    return path
'''

LEAK = '''def read(path):
    f = open(path)
    return f.read()
'''


def _three(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", SWALLOW)
    _write(root, "b.py", MAKEDIRS)
    _write(root, "c.py", LEAK)
    _write(root, "clean.py", "def f():\n    return 1\n")
    _commit_all(root)
    return root


# ---- one commit per finding ---------------------------------------------

def test_a_branch_is_made_with_one_commit_per_fixable_finding(tmp_path):
    root = _three(tmp_path)
    got = fb.build(root, "fixes", limit=5)
    assert got["branch"] == "fixes"
    assert len(got["commits"]) == 2, [c["finding"]["class"]
                                      for c in got["commits"]]
    classes = [c["finding"]["class"] for c in got["commits"]]
    assert "swallowed exception" in classes
    assert "unhandled path" in classes
    log = _git(root, "log", "--oneline", "master..fixes").splitlines()
    assert len(log) == 2


def test_each_commit_message_names_the_finding_the_file_and_the_cost(
        tmp_path):
    root = _three(tmp_path)
    got = fb.build(root, "fixes", limit=5)
    head = got["commits"][0]["head"]
    body = _git(root, "log", "-1", "--format=%B", head)
    assert "swallowed exception" in body
    assert "a.py" in body
    assert "Why it matters:" in body
    assert "invisible from the outside" in body


def test_the_tests_run_at_each_commit(tmp_path):
    root = _three(tmp_path)
    got = fb.build(root, "fixes", limit=5, test="python3 -c 'pass'")
    for c in got["commits"]:
        assert c["tests"]["ran"] is True
        assert c["tests"]["ok"] is True
    assert "tests passed at this commit" in got["text"]


def test_a_fix_that_breaks_the_tests_is_not_committed(tmp_path):
    root = _three(tmp_path)
    got = fb.build(root, "fixes", limit=1, test="python3 -c 'raise SystemExit(1)'")
    assert got["commits"] == []
    assert got["branch"] == ""
    assert got["left"]
    assert "the tests failed with it in place" in got["left"][0]["why"]
    # the file is exactly as it was
    assert open(os.path.join(root, "a.py"), encoding="utf-8").read() == SWALLOW
    assert _git(root, "branch", "--list", "fixes").strip() == ""


def test_a_finding_that_cannot_be_fixed_mechanically_is_left_out(tmp_path):
    root = _three(tmp_path)
    got = fb.build(root, "fixes", limit=5)
    left = [i["finding"]["class"] for i in got["left"]]
    assert "resource leak" in left
    why = [i["why"] for i in got["left"]
           if i["finding"]["class"] == "resource leak"][0]
    assert "cannot fix this one mechanically" in why
    assert "with block" in why


def test_the_report_counts_what_it_took_and_left(tmp_path):
    root = _three(tmp_path)
    got = fb.build(root, "fixes", limit=5)
    text = got["text"]
    assert "Took 2 of the top 5 findings" in text
    assert got["left"], "nothing was reported as left out"
    assert "Left out (%d):" % len(got["left"]) in text
    assert "no branch was merged or pushed" in text


def test_no_file_without_a_finding_is_touched(tmp_path):
    root = _three(tmp_path)
    before = open(os.path.join(root, "clean.py"), encoding="utf-8").read()
    fb.build(root, "fixes", limit=5)
    assert open(os.path.join(root, "clean.py"), encoding="utf-8").read() == before
    changed = _git(root, "diff", "--name-only", "master..fixes").split()
    assert sorted(changed) == ["a.py", "b.py"]


def test_a_dirty_tree_is_refused_before_anything_is_made(tmp_path):
    root = _three(tmp_path)
    _write(root, "a.py", SWALLOW + "\n# dirty\n")
    with pytest.raises(fb.BatchError) as e:
        fb.build(root, "fixes", limit=5)
    assert "uncommitted changes" in str(e.value)
    assert _git(root, "branch", "--list", "fixes").strip() == ""


def test_nothing_to_fix_is_refused(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", "def f():\n    return 1\n\n\nprint(f())\n")
    _commit_all(root)
    with pytest.raises(fb.BatchError) as e:
        fb.build(root, "fixes", limit=5)
    assert "nothing to fix" in str(e.value)


def test_the_limit_caps_how_many_it_takes(tmp_path):
    root = _three(tmp_path)
    got = fb.build(root, "fixes", limit=1)
    assert got["taken"] <= 1


def test_it_does_not_push_or_merge():
    src = open(fb.__file__, encoding="utf-8").read()
    for verb in ('"push"', '"merge"', '"rebase"'):
        assert verb not in src, verb


# ---- the tool ------------------------------------------------------------

class _Ctx:
    def __init__(self, data_dir):
        self.cfg = type("C", (), {"data_dir": data_dir})()
        self.store = type("S", (), {"kv_get": lambda k, d=None: d,
                                    "kv_set": lambda k, v: None})()

    def data_path(self, p):
        return os.path.join(self.cfg.data_dir, p)


class _App:
    """The stub carries what the real app guarantees.

    tools._fix_batch reads app.cfg.data_dir to decide where a version of the
    file is kept before a fix overwrites it, and every real app has a cfg, so
    a stub standing in for one carries a cfg too. The data dir here is the
    test's own, not the repo: copies kept inside the repo would make the tree
    dirty and the next _clean(root) check would refuse the batch.
    """

    def __init__(self, data_dir):
        self.cfg = type("C", (), {"data_dir": data_dir})()

    def trace(self, *a, **k):
        pass


def _run(coro):
    """One coroutine, one loop of its own.

    The thread's current event loop is whatever an earlier test left behind,
    and a test that ran before this one with asyncio.run() leaves none at all
    - which is how a file that passes on its own failed in a full run.
    """
    import asyncio
    return asyncio.run(coro)


def test_the_tool_builds_the_branch(tmp_path):
    from solus import tools
    root = _three(tmp_path)
    out = _run(tools._fix_batch({"branch": "fixes", "limit": 5,
                                 "test": "python3 -c 'pass'"}, _Ctx(root),
                                _App(str(tmp_path))))
    assert "Branch fixes:" in out
    assert "tests passed at this commit" in out
    assert len(_git(root, "log", "--oneline", "master..fixes").splitlines()) == 2
    # and the version each fix overwrote was kept, which is what the cfg is
    # read for: the store is under the app's data dir, not inside the repo
    from solus import checkpoints
    assert checkpoints.versions(str(tmp_path), "a.py"), "nothing was kept"
    assert not os.path.exists(os.path.join(root, "checkpoints"))


def test_the_tool_is_registered():
    from solus import tools
    src = open(tools.__file__, encoding="utf-8").read()
    assert '"fix_batch": _fix_batch' in src
