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


def test_the_summary_is_pytests_line_not_a_tests_own_output():
    """A chunk printed "9 failed, 175 passed in 74.37s" and the gate read a
    stray line above it as the summary: errors 1 with no error row, so the
    reconciliation check failed the run it had just measured.  A summary line
    carries a count and a duration; test output does not."""
    out = ("tests/test_x.py::test_y FAILED\n"
           "E   assert 1 error happened\n"
           "E   assert False\n"
           "1 failed, 2 passed in 3.21s\n")
    assert gate._summary_line(out) == "1 failed, 2 passed in 3.21s"
    assert gate._summary_line("E 9 error lines\nno summary here\n") == ""


def test_a_reconciling_chunk_is_observable():
    res = _res(shard="", collected=3, passed=2, failed_n=1, errors_n=0,
               failed=["tests/test_x.py::t0"], elapsed=30.0)
    assert gate.problems(res) == []


def test_merge_prints_counts_and_does_not_crash(tmp_path, monkeypatch, capsys):
    """--merge built a dict with no collect_rc, so problems() raised KeyError
    after printing the counts: a merge could not deliver a verdict at all."""
    import json
    import sys
    json.dump({"shard": "a", "cmd": "x", "collected": 3, "passed": 2,
               "failed_n": 1, "skipped": 0, "errors_n": 0,
               "failed": ["tests/test_a.py::test_x"], "errors": [], "rc": 1,
               "elapsed": 1.5, "summary": "1 failed, 2 passed in 1.00s"},
              open(os.path.join(str(tmp_path), "gate_shard_a.json"), "w"))
    monkeypatch.setattr(gate, "SHARD_DIR", str(tmp_path))
    monkeypatch.setattr(gate, "BASE", os.path.join(str(tmp_path), "none.json"))
    monkeypatch.setattr(sys, "argv", ["regress_gate.py", "--merge"])
    rc = gate.main()
    out = capsys.readouterr().out
    assert "collected 3, passed 2, failed 1" in out
    assert "Traceback" not in out
    assert rc == 1          # one red outside the baseline: a verdict, not a crash


def test_a_box_full_of_zombies_is_refused_before_the_suite_runs():
    """821 zombies under a PID 1 that never reaps made clone() fail with
    EAGAIN: every sandboxed test failed on a box fault and the merge still
    printed a line somebody could quote.  The gate must refuse to measure."""
    bad = gate._box_problems(821, 65, 0, "")
    assert len(bad) == 1 and "821 zombie" in bad[0]
    assert gate._box_problems(12, 65, 0, "") == []


def test_a_box_that_cannot_fork_is_refused_even_with_no_zombies():
    bad = gate._box_problems(0, 60, 1,
                             "bwrap: Creating new namespace failed: "
                             "Resource temporarily unavailable")
    assert len(bad) == 1 and "bwrap smoke test at 1 at once exited 1" in bad[0]


def test_the_preflight_refuses_without_running_the_suite(monkeypatch, capsys):
    import sys
    monkeypatch.setattr(gate, "_proc_counts", lambda: (900, 40))
    monkeypatch.setattr(gate, "_bwrap_smoke", lambda n=1: (1, "cannot fork"))
    monkeypatch.setattr(gate, "run_suite",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("the suite was run on a dead box")))
    monkeypatch.setattr(sys, "argv", ["regress_gate.py"])
    assert gate.main() == 2
    out = capsys.readouterr().out
    assert "box cannot fork" in out and "not run" in out


def test_the_zombie_count_can_be_waived_but_the_smoke_cannot():
    """The count is a proxy; forking is the thing.  A box with a pile can
    still be usable serially, so the count is waivable - the smoke is not."""
    assert gate._box_problems(821, 60, 0, "", allow_zombies=True) == []
    bad = gate._box_problems(0, 60, 1, "cannot fork", allow_zombies=True)
    assert len(bad) == 1 and "smoke test" in bad[0]


def test_the_smoke_runs_at_the_concurrency_the_suite_will_use(monkeypatch):
    """Serial forking and parallel forking are different questions, and the
    suite asks the second one.  The gate must ask it at GATE_N, not at 1."""
    seen = {}

    def fake_smoke(n=1):
        seen["n"] = n
        return 0, ""

    monkeypatch.setattr(gate, "_bwrap_smoke", fake_smoke)
    monkeypatch.setattr(gate, "_proc_counts", lambda: (0, 60))
    clean = {"shard": "", "cmd": "x", "rc": 0, "elapsed": 300.0,
             "collected": 2960, "collect_rc": 0, "passed": 2960,
             "failed_n": 0, "skipped": 0, "errors_n": 0, "failed": [],
             "errors": [], "summary": "2960 passed in 300.00s", "stderr": ""}
    monkeypatch.setattr(gate, "run_suite", lambda *a, **k: dict(clean))
    monkeypatch.setenv("GATE_N", "8")
    import sys
    monkeypatch.setattr(sys, "argv", ["regress_gate.py"])
    assert gate.main() == 0          # the box was verified, then measured
    assert seen["n"] == 8
