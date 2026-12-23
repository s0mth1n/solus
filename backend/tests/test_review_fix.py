import asyncio
import os
import types

import pytest

from stick import review, reviewfix as rf

MAKEDIRS = '''import os


def build(path):
    os.makedirs(path)
    return path
'''

SUBPROC = '''import subprocess


def run(cmd):
    return subprocess.run(cmd, capture_output=True)
'''

SWALLOW = '''def safe(fn):
    try:
        return fn()
    except Exception:
        pass
'''

LEAK = '''def read(path):
    f = open(path)
    return f.read()
'''

TEST_NO_ASSERT = '''def test_a():
    x = 1
'''


def _write(tmp_path, name, text):
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return str(p)


def _find(tmp_path, name, text, cls):
    p = _write(tmp_path, name, text)
    got = review.review(p)
    hits = [f for f in got["findings"] if f["class"] == cls]
    assert hits, [(f["class"], f["line"]) for f in got["findings"]]
    return p, hits[0]


def _read(p):
    with open(p, encoding="utf-8", newline="") as fh:
        return fh.read()


# ---- a mechanical fix, and the finding is gone --------------------------

def test_an_unhandled_path_is_fixed_and_the_finding_is_gone(tmp_path):
    p, finding = _find(tmp_path, "a.py", MAKEDIRS, "unhandled path")
    said = rf.fix(finding, p)
    assert said["applied"] is True
    assert said["finding_gone"] is True
    assert "exist_ok=True" in _read(p)
    # the proof is the re-review, not the edit
    assert "unhandled path" not in [f["class"]
                                    for f in review.review(p)["findings"]]


def test_a_subprocess_without_a_timeout_is_bounded(tmp_path):
    p, finding = _find(tmp_path, "b.py", SUBPROC, "unhandled path")
    said = rf.fix(finding, p)
    assert said["applied"] is True
    assert "timeout=60" in _read(p)
    assert said["finding_gone"] is True


def test_a_swallowed_exception_that_is_not_documented_is_surfaced(tmp_path):
    p, finding = _find(tmp_path, "c.py", SWALLOW, "swallowed exception")
    said = rf.fix(finding, p)
    assert said["applied"] is True
    assert "raise" in _read(p)
    assert said["finding_gone"] is True


def test_the_fix_touches_only_the_line_the_finding_named(tmp_path):
    p, finding = _find(tmp_path, "a.py", MAKEDIRS, "unhandled path")
    before = _read(p).splitlines()
    rf.fix(finding, p)
    after = _read(p).splitlines()
    assert len(before) == len(after)
    changed = [i for i, (a, b) in enumerate(zip(before, after)) if a != b]
    assert changed == [finding["line"] - 1], (changed, finding["line"])


TWICE = '''def a(fn):
    try:
        return fn()
    except Exception:
        pass


def b(fn):
    try:
        return fn()
    except Exception:
        pass
'''


def test_a_shape_that_appears_twice_is_still_fixed_once(tmp_path):
    """The edit path refuses an ambiguous region, so the region grows until
    it is the only one like it, and one of the two findings goes away."""
    p = _write(tmp_path, "twice.py", TWICE)
    got = review.review(p)
    assert len([f for f in got["findings"]
                if f["class"] == "swallowed exception"]) == 2
    said = rf.fix(got["findings"][0], p)
    assert said["applied"] is True
    after = review.review(p)
    assert len([f for f in after["findings"]
                if f["class"] == "swallowed exception"]) == 1


def test_fixing_one_of_two_findings_is_not_reported_as_fixing_both(tmp_path):
    p = _write(tmp_path, "twice.py", TWICE)
    got = review.review(p)
    said = rf.fix(got["findings"][0], p)
    assert said["finding_gone"] is True
    assert "1 thing worth fixing" in review.review(p)["text"]


# ---- what cannot be fixed mechanically says so --------------------------

def test_a_resource_leak_describes_the_change_instead_of_guessing(tmp_path):
    p, finding = _find(tmp_path, "d.py", LEAK, "resource leak")
    with pytest.raises(rf.FixError) as e:
        rf.fix(finding, p)
    assert "cannot fix this one mechanically" in str(e.value)
    assert "with block" in str(e.value)
    assert _read(p) == LEAK          # nothing was written


def test_a_test_that_cannot_fail_describes_the_change(tmp_path):
    p, finding = _find(tmp_path, "test_e.py", TEST_NO_ASSERT,
                       "test cannot fail")
    with pytest.raises(rf.FixError) as e:
        rf.propose(finding, _read(p))
    assert "assertion that would fail" in str(e.value)


def test_a_finding_pointing_past_the_end_is_refused(tmp_path):
    p = _write(tmp_path, "a.py", MAKEDIRS)
    with pytest.raises(rf.FixError) as e:
        rf.propose({"class": "unhandled path", "line": 99, "path": p}, _read(p))
    assert "not in the file any more" in str(e.value)


# ---- a fix that does not remove the finding is not delivered ------------

def test_a_fix_that_leaves_the_finding_reverts_the_file(tmp_path, monkeypatch):
    p, finding = _find(tmp_path, "a.py", MAKEDIRS, "unhandled path")
    real = review.review

    def still_there(path, diff_text=""):
        got = real(path, diff_text)
        got["findings"] = [dict(finding)]     # pretend it is still reported
        return got

    monkeypatch.setattr(review, "review", still_there)
    said = rf.fix(finding, p)
    assert said["applied"] is False
    assert said["reverted"] is True
    assert "still reports" in said["why"]
    assert _read(p) == MAKEDIRS


def test_a_fix_that_breaks_the_tests_is_put_back(tmp_path, monkeypatch):
    p, finding = _find(tmp_path, "a.py", MAKEDIRS, "unhandled path")
    said = rf.fix(finding, p, test="python3 -c 'raise SystemExit(1)'")
    assert said["applied"] is False
    assert said["reverted"] is True
    assert "tests failed" in said["why"]
    assert _read(p) == MAKEDIRS


def test_a_fix_with_passing_tests_is_kept_and_reported(tmp_path):
    p, finding = _find(tmp_path, "a.py", MAKEDIRS, "unhandled path")
    said = rf.fix(finding, p, test="python3 -c 'pass'")
    assert said["applied"] is True
    assert said["tests"]["ok"] is True
    assert "The tests passed." in rf.render(said, finding)


def test_a_clean_file_has_nothing_to_fix(tmp_path):
    p = _write(tmp_path, "clean.py", "def f():\n    return 1\n")
    with pytest.raises(rf.FixError) as e:
        rf.pick(review.review(p)["findings"], "1")
    assert "nothing in the review to fix" in str(e.value)


def test_pick_takes_a_number_or_a_class(tmp_path):
    findings = [{"class": "race", "line": 1}, {"class": "resource leak",
                                              "line": 2}]
    assert rf.pick(findings, "1")["class"] == "race"
    assert rf.pick(findings, "2")["class"] == "resource leak"
    assert rf.pick(findings, "resource leak")["line"] == 2
    with pytest.raises(rf.FixError) as e:
        rf.pick(findings, "9")
    assert "only 2 findings" in str(e.value)


# ---- the tool ------------------------------------------------------------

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


def test_the_tool_cards_the_diff_then_fixes_and_re_reviews(tmp_path):
    from stick import tools
    p = _write(tmp_path, "a.py", MAKEDIRS)
    app = _App()
    out = _run(tools._fix_finding({"target": p, "which": "1",
                                   "test": "python3 -c 'pass'"},
                                  _Ctx(str(tmp_path)), app))
    assert app.cards, "the diff was never shown"
    assert "exist_ok=True" in app.cards[0]
    assert "The review no longer reports that finding" in out
    assert "exist_ok=True" in _read(p)


def test_the_tool_writes_nothing_when_he_says_no(tmp_path):
    from stick import tools
    p = _write(tmp_path, "a.py", MAKEDIRS)
    out = _run(tools._fix_finding({"target": p}, _Ctx(str(tmp_path)),
                                  _App(grant=False)))
    assert out.startswith("denied:")
    assert _read(p) == MAKEDIRS


def test_the_tool_reports_a_finding_it_cannot_fix_mechanically(tmp_path):
    from stick import tools
    p = _write(tmp_path, "d.py", LEAK)
    out = _run(tools._fix_finding({"target": p}, _Ctx(str(tmp_path)),
                                  _App()))
    assert out.startswith("error:")
    assert "cannot fix this one mechanically" in out
    assert "The finding:" in out
    assert _read(p) == LEAK


def test_the_tool_is_registered():
    from stick import tools
    src = open(tools.__file__, encoding="utf-8").read()
    assert '"fix_finding": _fix_finding' in src
