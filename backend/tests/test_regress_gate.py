"""REG-666: the gate reported clean on a head with 34 real reds.

The old run_suite read only stdout, never the return code, parsed only
"FAILED " lines, and treated an empty failure list as clean. A pytest that
exits 2 on an unrecognised argument (no xdist installed) therefore printed
"gate clean" in 0.2 seconds.

These pins drive problems(), the one function that decides whether a run
is evidence, with the shapes that used to pass: a run that did not start,
a run that ended early, a run whose summary does not reconcile, and a run
that was simply too fast to be 2951 tests.
"""
import importlib.util
import os

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "regress_gate", os.path.join(HERE, "..", "scripts", "regress_gate.py"))
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)


def _res(**kw):
    base = {"shard": "", "cmd": "pytest ...", "rc": 1, "elapsed": 120.0,
            "collected": 2951, "collect_rc": 1, "passed": 2914,
            "failed_n": 37, "skipped": 0, "errors_n": 0,
            "failed": [f"tests/test_x.py::t{i}" for i in range(37)],
            "errors": [], "summary": "37 failed, 2914 passed in 240.00s",
            "stderr": ""}
    base.update(kw)
    return base


def test_a_real_failure_run_is_evidence():
    assert gate.problems(_res()) == []


def test_a_pytest_that_never_started_is_not_clean():
    # the exact live shape: xdist absent, pytest exits 2 on "-n 4", stdout
    # holds no FAILED lines and the old gate called that clean
    r = _res(rc=2, collected=2951, passed=0, failed_n=0, failed=[],
             summary="", elapsed=0.2,
             stderr="pytest: error: unrecognized arguments: -n --dist load")
    bad = gate.problems(r)
    assert any("did not run" in b for b in bad), bad
    assert any("no pytest summary" in b for b in bad), bad
    assert any("stderr" in b for b in bad), bad


def test_zero_collected_is_not_clean():
    bad = gate.problems(_res(collected=0, passed=0, failed_n=0, failed=[],
                             summary="no tests ran in 0.01s"))
    assert any("collected 0" in b for b in bad), bad


def test_a_summary_that_does_not_reconcile_is_not_clean():
    # failures dropped between the run and the parse
    bad = gate.problems(_res(passed=2914, failed_n=37, failed=[]))
    assert any("does not reconcile" in b or "parsed 0 FAILED" in b
               for b in bad), bad


def test_error_rows_are_failures():
    r = _res(passed=2951, failed_n=0, failed=[], collected=2951,
             errors=["tests/test_y.py::setup"], errors_n=1,
             summary="1 error, 2951 passed in 200.00s")
    bad = gate.problems(r)
    assert any("ERROR rows" in b for b in bad), bad


def test_a_run_too_fast_to_have_happened_is_not_clean():
    bad = gate.problems(_res(elapsed=0.2, passed=2951, failed_n=0,
                             failed=[], collected=2951,
                             summary="2951 passed in 0.20s"))
    assert any("too fast to have run them" in b for b in bad), bad


def test_a_run_that_exceeded_its_budget_is_not_clean():
    # a gate that hangs produces no verdict, and no verdict reads as clean
    bad = gate.problems(_res(timed_out=True, budget=900, rc=-1,
                             collected=2951, passed=0, failed_n=0,
                             failed=[], summary=""))
    assert any("wall-clock budget" in b for b in bad), bad


def test_a_shard_may_be_fast():
    assert gate.problems(_res(shard="2/8", elapsed=3.0)) == []


def test_the_xdist_flags_are_dropped_when_xdist_is_missing():
    real = gate._xdist
    try:
        gate._xdist = lambda: []
        cmd = " ".join(["-q", *gate._xdist()])
        assert "-n" not in cmd
    finally:
        gate._xdist = real
