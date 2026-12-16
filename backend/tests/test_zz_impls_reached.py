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
"""

import pytest

from conftest import REACHED_TOOLS
from solus import tools as T


def test_every_registered_impl_is_reached_by_a_test(request):
    # a suite-wide question, so it only means anything over the whole suite:
    # one file in isolation would red on every tool that file does not use
    if len(request.session.items) < 500:
        pytest.skip("suite-wide check: run the whole suite, not one file")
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
