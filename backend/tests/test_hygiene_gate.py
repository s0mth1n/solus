import os
import subprocess

import pytest

from solus import hygienegate as hg


def _git(root, *args):
    return subprocess.run(["git"] + list(args), cwd=root, capture_output=True,
                          text=True, check=True).stdout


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


def _commit(root, msg="base"):
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", msg)


CLEAN = '''def work(fn):
    try:
        return fn()
    except Exception:
        raise


def other():
    return 1
'''

SWALLOW = '''def work(fn):
    try:
        return fn()
    except Exception:
        pass


def other():
    return 1
'''

TWO_SWALLOWS = '''def work(fn):
    try:
        return fn()
    except Exception:
        pass


def other():
    try:
        return 1
    except Exception:
        pass
'''


# ---- what the change added ----------------------------------------------

def test_a_new_swallowed_exception_is_reported_against_the_change(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", CLEAN)
    _commit(root)
    _write(root, "a.py", SWALLOW)
    got = hg.score(root)
    assert len(got["added"]) == 1
    a = got["added"][0]
    assert a["class"] == "swallowed exception"
    assert (a["was"], a["now"]) == (0, 1)
    assert "0 before" in got["text"] or "1 now, 0 before" in got["text"]


def test_a_change_that_removes_one_is_reported_as_the_good_direction(
        tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", SWALLOW)
    _commit(root)
    _write(root, "a.py", CLEAN)
    got = hg.score(root)
    assert got["added"] == []
    assert len(got["removed"]) == 1
    assert got["removed"][0]["was"] == 1 and got["removed"][0]["now"] == 0
    assert "the good direction" in got["text"]


def test_existing_debt_in_the_same_file_does_not_drown_the_new_finding(
        tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", SWALLOW)          # one already there
    _commit(root)
    _write(root, "a.py", TWO_SWALLOWS)     # the change adds a second
    got = hg.score(root)
    assert len(got["added"]) == 1
    assert got["added"][0]["now"] == 2 and got["added"][0]["was"] == 1
    # the new one is listed as new, with the one that was already there in
    # its own count, so the change is not credited with the old debt
    assert "New in this change" in got["text"]
    assert "2 now, 1 before" in got["text"]


def test_a_change_that_adds_nothing_says_so(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", CLEAN)
    _commit(root)
    _write(root, "a.py", CLEAN.replace("return 1", "return 2"))
    got = hg.score(root)
    assert got["added"] == [] and got["removed"] == []
    assert "adds nothing that would cost him later" in got["text"]


def test_a_staged_change_is_scored_against_the_index(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", CLEAN)
    _commit(root)
    _write(root, "a.py", SWALLOW)
    _git(root, "add", "-A")
    got = hg.score(root, staged=True)
    assert got["what"] == "the staged change"
    assert len(got["added"]) == 1


def test_a_branch_is_scored_against_its_base(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", CLEAN)
    _commit(root)
    _git(root, "checkout", "-q", "-b", "work")
    _write(root, "a.py", SWALLOW)
    _commit(root, "add the swallow")
    got = hg.score(root, base="master")
    assert "against master" in got["what"]
    assert len(got["added"]) == 1


# ---- honest about what it cannot compare --------------------------------

def test_an_untracked_file_is_not_counted_as_all_new(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", CLEAN)
    _commit(root)
    _git(root, "add", "-A")
    _write(root, "b.py", SWALLOW)
    _git(root, "add", "-A")                # staged, so it shows in the diff
    got = hg.score(root, staged=True)
    assert got["added"] == []
    assert any("no base version of b.py" in u for u in got["uncomparable"])
    assert "not counted as new" in got["text"]


def test_dead_code_is_not_judged_and_the_report_says_so(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", CLEAN)
    _commit(root)
    _write(root, "a.py", CLEAN + "\n\ndef never_called():\n    return 3\n")
    got = hg.score(root)
    assert got["dead_code_judged"] is False
    assert "did not judge dead code" in got["text"]
    assert got["added"] == []


def test_a_change_with_no_python_file_says_so(tmp_path):
    root = _repo(tmp_path)
    _write(root, "notes.md", "hello\n")
    _commit(root)
    _write(root, "notes.md", "hello again\n")
    got = hg.score(root)
    assert "changes no python file" in got["text"]


# ---- the tool ------------------------------------------------------------

class _Ctx:
    def __init__(self, data_dir):
        self.cfg = type("C", (), {"data_dir": data_dir})()
        self.store = type("S", (), {"kv_get": lambda k, d=None: d,
                                    "kv_set": lambda k, v: None})()

    def data_path(self, p):
        return os.path.join(self.cfg.data_dir, p)


class _App:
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


def test_the_tool_scores_a_change(tmp_path):
    from solus import tools
    root = _repo(tmp_path)
    _write(root, "a.py", CLEAN)
    _commit(root)
    _write(root, "a.py", SWALLOW)
    out = _run(tools._hygiene_gate({}, _Ctx(root), _App()))
    assert "Scoring the uncommitted change" in out
    assert "swallowed exception" in out
    assert "1 now, 0 before" in out


def test_the_tool_is_registered():
    from solus import tools
    src = open(tools.__file__, encoding="utf-8").read()
    assert '"hygiene_gate": _hygiene_gate' in src


def test_the_gate_issues_no_git_write():
    src = open(hg.__file__, encoding="utf-8").read()
    for verb in ('"add"', '"commit"', '"push"', '"stash"', '"checkout"'):
        assert verb not in src, verb
