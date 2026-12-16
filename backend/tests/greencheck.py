"""greencheck: make a green that never ran visible.

Three ways a test reports success without testing anything, all seen on this
project in one night:

  (a) it passed and executed no assertion at all - an early return, an
      exception swallowed, or a body that never got to the assert;
  (b) it passed and no line of the thing it names ever executed - the
      assertion was satisfied before any of the code under test ran
      ("assert target is not None" against a function nobody called);
  (c) it was skipped, xfailed or errored and still counted as a pass by
      whoever read the summary.

TWO LIMITS, measured rather than assumed, and the reason (b) exists:

  * assertions inside a non-test module are NOT rewritten by pytest, so
    pytest_assertion_pass never sees them and the assertion count can
    under-report a test that really does assert through a helper. That is
    why (a) is only a violation when nothing was asserted AND nothing ran.
  * a satisfied assertion says nothing about what ran. "assert target is not
    None" is a passing assertion about a function that was never called.
    Counting assertions cannot tell you the code was exercised; only the
    trace can.

AND THE INSTRUMENT MUST PROVE IT FIRED. pytest caches rewritten bytecode in
__pycache__, so a run made before enable_assertion_pass_hook was set keeps
executing the old bytecode and the hook silently never fires - which looks
exactly like a hook with nothing to report. This plugin therefore refuses to
report a clean run unless it saw at least one assertion pass, and the row
that uses it runs with a fresh cache directory every time
(pytest -p no:cacheprovider with PYTHONPYCACHEPREFIX pointed at a temp dir).

Usage:
    python3 -m pytest -p greencheck -o enable_assertion_pass_hook=true \\
        -p no:cacheprovider ...

A test declares what it must exercise with a marker; a test that declares
nothing is skipped by the check and COUNTED in the summary, because that
number is the real finding about the suite:

    @pytest.mark.greencheck_targets("solus/store.py")
    def test_the_key_keeps_its_label(): ...

Set GREENCHECK_REPORT=<path> to also write the findings as JSON.
"""
import collections
import json
import os
import sys

import pytest

_GC = None


def _state(config):
    return getattr(config, "_greencheck", None)


_CONFIG = None


def pytest_configure(config):
    global _GC, _CONFIG
    _CONFIG = config
    config.addinivalue_line(
        "markers",
        "greencheck_targets(path): the file this test must exercise, "
        "relative to the directory pytest was started in")
    config._greencheck = {
        "asserts": collections.Counter(),
        "touched": {},
        "targets": {},
        "armed": False,
    }
    config._greencheck_report = {}
    _GC = config._greencheck


def pytest_collection_modifyitems(config, items):
    st = _state(config)
    if st is None:
        return
    for item in items:
        mark = item.get_closest_marker("greencheck_targets")
        if not mark or not mark.args:
            st["targets"][item.nodeid] = []
            continue
        want = []
        for rel in mark.args:
            want.append(os.path.abspath(str(rel)))
        st["targets"][item.nodeid] = want


def pytest_assertion_pass(item, lineno, orig, expl):
    st = _state(item.config)
    if st is not None:
        st["asserts"][item.nodeid] += 1
        st["armed"] = True


def _tracer(files, sink):
    files = tuple(files)

    def local(frame, event, arg):
        if event == "line" and frame.f_code.co_filename in files:
            sink.add(frame.f_code.co_filename)
        return local

    def glob(frame, event, arg):
        if event == "call" and frame.f_code.co_filename in files:
            sink.add(frame.f_code.co_filename)
            return local
        return None

    return glob


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    st = _state(item.config)
    if st is None:
        yield
        return
    want = st["targets"].get(item.nodeid) or []
    if not want:
        yield
        return
    sink = set()
    old = sys.gettrace()
    sys.settrace(_tracer(want, sink))
    try:
        yield
    finally:
        sys.settrace(old)
    st["touched"][item.nodeid] = sink


def _findings(config):
    st = _state(config)
    rep = config._greencheck_report or {}
    empty, unexercised, undeclared, notrun = [], [], [], []
    for nodeid, outcome in sorted(rep.items()):
        if outcome in ("skipped", "xfailed", "error"):
            notrun.append((nodeid, outcome))
            continue
        if outcome != "passed":
            continue
        if not st["targets"].get(nodeid):
            undeclared.append(nodeid)
            continue
        asserts = st["asserts"].get(nodeid, 0)
        touched = st["touched"].get(nodeid) or set()
        if not touched:
            unexercised.append((nodeid, asserts))
        elif not asserts:
            empty.append(nodeid)
    return empty, unexercised, undeclared, notrun


def pytest_runtest_logreport(report):
    if _CONFIG is None:
        return
    st = _state(_CONFIG)
    if st is None or not hasattr(_CONFIG, "_greencheck_report"):
        return
    rep = _CONFIG._greencheck_report
    if report.when == "call":
        rep[report.nodeid] = report.outcome
    elif report.when == "setup" and report.outcome == "skipped":
        rep[report.nodeid] = "skipped"
    elif report.outcome == "failed" and report.when != "call":
        rep[report.nodeid] = "error"


def _write_report(config):
    st = _state(config)
    path = os.environ.get("GREENCHECK_REPORT")
    if not path or st is None:
        return
    empty, unexercised, undeclared, notrun = _findings(config)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({
            "armed": st["armed"],
            "no_code_under_test_ran": [n for n, _ in unexercised],
            "nothing_asserted": empty,
            "did_not_run": [n for n, _ in notrun],
            "declared_nothing": undeclared,
            "asserts": dict(st["asserts"]),
        }, f, indent=1)


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    st = _state(config)
    if st is None:
        return
    tr = terminalreporter
    tr.write_sep("-", "greencheck: did the green ones actually run?")
    _write_report(config)
    if not st["armed"]:
        tr.write_line(
            "  THE INSTRUMENT DID NOT FIRE: no assertion-pass hook was ever "
            "called. Run with -o enable_assertion_pass_hook=true and a fresh "
            "bytecode cache; a clean report from an unarmed instrument means "
            "nothing.")
        return
    empty, unexercised, undeclared, notrun = _findings(config)
    for nodeid, asserts in unexercised:
        tr.write_line(f"  NO CODE UNDER TEST RAN   {nodeid} "
                      f"({asserts} assertion(s) passed anyway)")
    for nodeid in empty:
        tr.write_line(f"  NOTHING ASSERTED         {nodeid}")
    for nodeid, why in notrun:
        tr.write_line(f"  DID NOT RUN ({why})     {nodeid}")
    tr.write_line(
        f"  declared nothing: {len(undeclared)} test(s) - this number is the "
        f"real finding, not a rounding error")



@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    config = session.config
    st = _state(config)
    if st is None:
        return None
    empty, unexercised, undeclared, notrun = _findings(config)
    if not st["armed"]:
        session.exitstatus = 1
        return 1
    if empty or unexercised:
        session.exitstatus = 1
        return 1
    return None
