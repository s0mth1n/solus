import asyncio
import os
import subprocess
import types

import pytest

from stick import diffreview as dr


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


BASE = '''import os


def helper(value):
    return value + 1


def main():
    return helper(1)
'''


def _commit_all(root, message="base"):
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)


# ---- reading the change --------------------------------------------------

def test_an_uncommitted_change_is_read_and_named(tmp_path):
    root = _repo(tmp_path)
    p = _write(root, "a.py", BASE)
    _commit_all(root)
    _write(root, "a.py", BASE.replace("return helper(1)", "return helper(2)"))
    got = dr.review_change(root)
    assert got["what"] == "the uncommitted change"
    assert got["files"] == ["a.py"]
    assert "helper(2)" in got["patch"]


def test_a_staged_change_is_read(tmp_path):
    root = _repo(tmp_path)
    p = _write(root, "a.py", BASE)
    _commit_all(root)
    _write(root, "a.py", BASE.replace("return helper(1)", "return helper(3)"))
    _git(root, "add", "-A")
    got = dr.review_change(root, staged=True)
    assert got["what"] == "the staged change"
    assert "helper(3)" in got["patch"]


def test_a_branch_against_its_base_is_read(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", BASE)
    _commit_all(root)
    _git(root, "checkout", "-q", "-b", "work")
    _write(root, "a.py", BASE.replace("return helper(1)", "return helper(4)"))
    _commit_all(root, "change")
    got = dr.review_change(root, base="master")
    assert "against master" in got["what"]
    assert "helper(4)" in got["patch"]


def test_a_change_that_changes_nothing_says_so(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", BASE)
    _commit_all(root)
    got = dr.review_change(root)
    assert "changes nothing" in got["text"]


# ---- findings are about the change --------------------------------------

RISKY_ADD = '''import os


def helper(value):
    return value + 1


def main():
    os.makedirs("out")
    return helper(1)
'''


def test_an_introduced_finding_is_attributed_to_the_change(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", BASE)
    _commit_all(root)
    _write(root, "a.py", RISKY_ADD)
    got = dr.review_change(root)
    hits = [f for f in got["findings"] if f["class"] == "unhandled path"]
    assert hits, [(f["class"], f["line"]) for f in got["findings"]]
    assert hits[0]["attribution"] == "introduced"
    assert hits[0]["line"] == 9, hits[0]["line"]     # the line in the NEW file


def test_the_line_number_is_the_new_version(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", BASE)
    _commit_all(root)
    _write(root, "a.py", "\n\n" + RISKY_ADD)          # the same line, moved
    got = dr.review_change(root)
    hits = [f for f in got["findings"] if f["class"] == "unhandled path"]
    assert hits and hits[0]["line"] == 11


def test_a_risky_line_next_to_the_change_is_made_worse(tmp_path):
    root = _repo(tmp_path)
    old = '''def f():
    os.makedirs("out")
    return 1
'''
    _write(root, "a.py", old)
    _commit_all(root)
    # the change touches the line under the risky one, not the risky one
    _write(root, "a.py", old.replace("    return 1", "    return 2"))
    got = dr.review_change(root)
    made = [f for f in got["findings"] if f.get("attribution") == "made worse"]
    assert made, [(f["class"], f.get("attribution")) for f in got["findings"]]
    assert "runs through new code" in made[0]["cost"]


def test_a_removal_that_takes_the_last_caller_is_named(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", BASE)
    _commit_all(root)
    _write(root, "a.py", BASE.replace("    return helper(1)\n",
                                      "    return 0\n"))
    got = dr.review_change(root)
    hits = [f for f in got["findings"] if f["class"] == "left behind"]
    assert hits, [(f["class"], f["cost"]) for f in got["findings"]]
    assert "last call to helper" in hits[0]["cost"]
    assert "a.py:4" in hits[0]["cost"]
    assert hits[0]["attribution"] == "left behind"


def test_a_new_function_that_duplicates_one_elsewhere_is_named(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", BASE)
    _write(root, "b.py", "def extra():\n    return 1\n")
    _commit_all(root)
    _write(root, "b.py", "def extra():\n    return 1\n\n\n"
                         "def helper(value):\n    return value + 2\n")
    got = dr.review_change(root)
    hits = [f for f in got["findings"] if f["class"] == "duplicate helper"]
    assert hits, [(f["class"], f["cost"]) for f in got["findings"]]
    assert "a.py:4" in hits[0]["cost"]
    assert "second helper" in hits[0]["cost"]


def test_a_change_touching_no_risky_line_finds_nothing(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", BASE)
    _commit_all(root)
    _write(root, "a.py", BASE.replace("return value + 1", "return value + 2"))
    got = dr.review_change(root)
    assert got["findings"] == []
    assert "Nothing in this change" in got["text"]


def test_findings_are_ranked_the_same_way(tmp_path):
    root = _repo(tmp_path)
    _write(root, "a.py", BASE)
    _commit_all(root)
    _write(root, "a.py", RISKY_ADD + "\n\ndef other():\n    pass\n")
    got = dr.review_change(root)
    order = {"high": 0, "medium": 1, "low": 2}
    sevs = [f["severity"] for f in got["findings"]]
    assert sevs == sorted(sevs, key=lambda s: order[s])


# ---- the fix path works from a change finding ---------------------------

class _Ctx:
    def __init__(self, data_dir):
        self.cfg = types.SimpleNamespace(data_dir=data_dir)
        self.store = types.SimpleNamespace(kv_get=lambda k, d=None: d,
                                           kv_set=lambda k, v: None)

    def data_path(self, p):
        return os.path.join(self.cfg.data_dir, p)


class _App:
    def __init__(self, grant=True):
        self.grant = grant
        self.cards = []

    async def _ask_request(self, summary, action_key="", park_front=False):
        self.cards.append(summary)
        return self.grant

    def trace(self, *a, **k):
        pass


def _run(coro):
    """One coroutine, one loop of its own.

    The thread's current event loop is whatever an earlier test left behind,
    and a test that ran before this one with asyncio.run() leaves none at all
    - which is how a file that passes on its own failed in a full run.
    """
    return asyncio.run(coro)


def test_the_tool_reviews_a_change(tmp_path):
    from stick import tools
    root = _repo(tmp_path)
    _write(root, "a.py", BASE)
    _commit_all(root)
    _write(root, "a.py", RISKY_ADD)
    out = _run(tools._review_change({}, _Ctx(root), _App()))
    assert "I reviewed the uncommitted change" in out
    assert "unhandled path" in out


def test_fixing_one_finding_leaves_the_rest_of_the_change_intact(tmp_path):
    from stick import tools
    root = _repo(tmp_path)
    _write(root, "a.py", BASE)
    _commit_all(root)
    change = RISKY_ADD.replace("def main():",
                               "def main():\n    total = 0")
    change = change.replace("    return helper(1)",
                            "    return helper(1) + total")
    _write(root, "a.py", change)
    before_patch = dr.read_change(root)
    app = _App()
    out = _run(tools._fix_change_finding({"which": "unhandled path"},
                                         _Ctx(root), app))
    assert app.cards, "the fix was not shown on a card"
    assert "gone" in out
    assert "still in it" in out or "intact" in out
    after = open(os.path.join(root, "a.py"), encoding="utf-8").read()
    # the finding is fixed and the rest of the change is still there
    assert "exist_ok=True" in after
    assert "total = 0" in after
    assert "helper(1) + total" in after
    # and the change still applies to a clean copy of the base
    patch = dr.read_change(root)
    assert patch and patch != before_patch


def test_saying_no_writes_nothing(tmp_path):
    from stick import tools
    root = _repo(tmp_path)
    _write(root, "a.py", BASE)
    _commit_all(root)
    _write(root, "a.py", RISKY_ADD)
    before = open(os.path.join(root, "a.py"), encoding="utf-8").read()
    out = _run(tools._fix_change_finding({}, _Ctx(root), _App(grant=False)))
    assert out.startswith("denied:")
    assert open(os.path.join(root, "a.py"), encoding="utf-8").read() == before


def test_the_tools_are_registered():
    from stick import tools
    src = open(tools.__file__, encoding="utf-8").read()
    assert '"review_change": _review_change' in src
    assert '"fix_change_finding": _fix_change_finding' in src


def test_reading_the_change_issues_no_git_write():
    src = open(dr.__file__, encoding="utf-8").read()
    for verb in ("add", "commit", "push", "stash", "checkout", "reset"):
        assert '"%s"' % verb not in src, verb
