"""The behaviour suite's own runner: a pre-existing failure is reported as
pre-existing, a new one is loud, and a fixed one asks to leave the list.

The point of the suite is that a red run on a box that lies cannot be read by
eye, so the baseline has to be judged in code. These tests drive the runner
with three behaviours it is easy to reason about: one that fails, one that
passes, one that crashes.
"""
import json
import os

import pytest

from evals import behaviour as B


async def b_fails():
    """a behaviour that fails"""
    assert 1 == 2, "nope"


async def b_passes():
    """a behaviour that passes"""


async def b_crashes():
    """a behaviour that crashes"""
    raise KeyError("boom")


async def b_hangs():
    """a behaviour that hangs"""
    import asyncio
    await asyncio.sleep(30)


def test_a_new_failure_is_a_failure_and_says_so(capsys):
    res = B.run_all(cases=[b_fails, b_passes], baseline={})
    got = {r["behaviour"]: r["status"] for r in res}
    assert got == {"fails": "FAIL", "passes": "PASS"}
    text = B.report(res)
    assert "1 new failure" in text
    assert "NEW FAILURES" in text and "! fails: nope" in text


def test_a_known_failure_is_pre_existing_and_not_a_regression():
    res = B.run_all(cases=[b_fails, b_passes],
                    baseline={"fails": "no bubblewrap on this box"})
    got = {r["behaviour"]: r["status"] for r in res}
    assert got == {"fails": "PRE-EXISTING", "passes": "PASS"}
    text = B.report(res)
    assert "0 new failure" in text
    assert "NEW FAILURES" not in text
    # the reason travels with it: the next reader must not have to guess
    assert "no bubblewrap on this box" in text


def test_a_listed_behaviour_that_now_passes_asks_to_leave_the_list():
    res = B.run_all(cases=[b_passes], baseline={"passes": "was broken"})
    assert res[0]["status"] == "FIXED"
    assert "remove it from the baseline" in B.report(res)


def test_a_crash_and_a_hang_are_failures_not_errors():
    res = B.run_all(cases=[b_crashes, b_hangs], timeout=0.4, baseline={})
    got = {r["behaviour"]: r["status"] for r in res}
    assert got == {"crashes": "FAIL", "hangs": "FAIL"}
    assert "KeyError" in [r for r in res if r["behaviour"] == "crashes"][0][
        "detail"]


def test_the_baseline_file_is_read_as_a_map_and_a_broken_one_is_empty(
        tmp_path):
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"x": "why"}), encoding="utf-8")
    assert B.load_baseline(str(good)) == {"x": "why"}
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert B.load_baseline(str(bad)) == {}
    assert B.load_baseline(str(tmp_path / "missing.json")) == {}


def test_the_suite_itself_is_short_and_needs_no_browser():
    """The suite has to run in a couple of minutes on a box with no chromium
    and no bubblewrap: every behaviour is a conversation."""
    from evals.behaviours import CASES
    assert len(CASES) >= 12
    for fn in CASES:
        assert fn.__doc__, f"{fn.__name__} has no one-line description"
    src = open(os.path.join(os.path.dirname(B.__file__), "behaviours.py"),
               encoding="utf-8").read()
    for forbidden in ("browser_", "phone_tap", "shell("):
        assert forbidden not in src, f"a behaviour reaches for {forbidden}"
