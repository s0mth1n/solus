"""Every impl in _IMPLS is reached by some test.

count_tools.py proves every offered tool has an impl; it cannot see an impl
nothing ever calls. react was the second time tonight: a handler existed and
no path reached it, and nothing went red (12-17).

The file name starts with zz so it runs after the rest of the suite in a
normal serial run; the counter lives in conftest and records every call
through solus.tools.run_tool. The wrapper is installed in pytest_configure,
which runs before collection, so a module that does `from solus.tools import
run_tool` at import time binds the wrapper too - a direct import is counted,
not a bypass. If this ever reds on a tool you know is tested, the cause is
something else: a call made before conftest configured, or a test that
patches run_tool itself.

Under xdist (main 12-19) each worker only sees its own share of the calls,
so the test steps aside in a worker and the controller judges the union of
every worker's calls at the end of the run (conftest.reach_verdict); the
finding is a terminal section headed "every registered impl is reached (all
workers)" and the run exits 1. A test that calls an impl function directly
(tools._name(...)) does not count: only a call through run_tool reaches the
wiring this check is about.
"""

import pytest

from conftest import REACH_MIN_ITEMS, REACHED_TOOLS, reach_verdict
from solus import tools as T


def test_every_registered_impl_is_reached_by_a_test(request):
    # a suite-wide question, so it only means anything over the whole suite:
    # one file in isolation would red on every tool that file does not use
    if len(request.session.items) < 500:
        pytest.skip("suite-wide check: run the whole suite, not one file")
    if hasattr(request.config, "workerinput"):
        # one xdist worker saw only its own share of the calls; the
        # controller judges the union at the end (conftest.reach_verdict)
        pytest.skip("under xdist the controller checks every worker's calls "
                    "together at the end of the run")
    unreached = sorted(n for n in T._IMPLS if n not in REACHED_TOOLS)
    assert not unreached, (
        "these tools have an impl that no test reaches, so nothing would "
        "notice if the wiring disappeared: " + ", ".join(unreached))


def test_the_checker_flags_a_tool_nothing_reaches(monkeypatch):
    """Proves the check itself, without needing a full-suite run: a tool
    registered in _IMPLS that no test calls must come out unreached."""
    monkeypatch.setitem(T._IMPLS, "zz_never_called", lambda a, c, ap: "x")
    unreached = sorted(n for n in T._IMPLS if n not in REACHED_TOOLS)
    assert "zz_never_called" in unreached, unreached


def _rep(reached, impls=("a", "b", "c"), items=REACH_MIN_ITEMS):
    return {"items": items, "reached": list(reached), "impls": list(impls)}


def test_under_xdist_a_tool_any_worker_reached_counts_as_reached():
    """The union, not one worker's share: a tool reached on one worker and
    not on the other is reached; one no worker reached is named."""
    unreached, why = reach_verdict(2, [_rep(["a"]), _rep(["b"])])
    assert (unreached, why) == (["c"], "")
    assert reach_verdict(2, [_rep(["a", "c"]), _rep(["b"])]) == ([], "")


def test_under_xdist_a_partial_or_crashed_run_is_not_judged():
    # a selection smaller than the suite says nothing about the suite
    assert reach_verdict(1, [_rep([], items=REACH_MIN_ITEMS - 1)])[0] is None
    # a worker that never reported took its calls with it
    unreached, why = reach_verdict(3, [_rep(["a"]), _rep(["b"])])
    assert unreached is None and "2 of 3" in why
    assert reach_verdict(0, [])[0] is None
