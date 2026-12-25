"""A green that never ran is made visible, and the instrument proves it fired.

Four ways this project produced a green that proved nothing in one night:
a suite that reported 17 of 17 while the tree would not start, a test whose
assertion was satisfied before the code did anything, a case that was
skipped or errored and still counted as a pass, and - the one that nearly
shipped this row dead - a measuring hook that never fired and therefore
reported nothing, which reads exactly like a hook with nothing to report.

The check itself is tests/greencheck.py. This row drives it against six small
cases, one per shape plus an honest control, and pins the three things that
make it trustworthy: it fires, it names each shape, and it refuses to report
clean when it did not fire.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent
CASES = "tests/greenfix"

HONEST = f"{CASES}/case_honest.py::test_the_sum_is_right"
BEFORE_CODE = f"{CASES}/case_before_code.py::test_the_target_exists"
NOTHING_ASSERTED = f"{CASES}/case_nothing_asserted.py::test_it_calls_but_never_asserts"
SWALLOWED = f"{CASES}/case_swallow.py::test_it_swallows_the_error"
SKIPPED = f"{CASES}/case_skip.py::test_it_is_skipped"
UNDECLARED = f"{CASES}/case_undeclared.py::test_it_declares_nothing"


def _run(tmp_path, armed, cache, strict=None):
    """One run of the check over the cases, in its own process."""
    report = tmp_path / "report.json"
    env = dict(os.environ)
    env["GREENCHECK_REPORT"] = str(report)
    env["PYTHONPYCACHEPREFIX"] = str(cache)
    env["PYTHONPATH"] = str(HERE)
    args = [sys.executable, "-m", "pytest", "-p", "greencheck",
            "-o", "python_files=case_*.py", "-p", "no:cacheprovider", "-q"]
    if armed:
        args += ["-o", "enable_assertion_pass_hook=true"]
    if strict is not None:
        args.append(f"--greencheck-strict={strict}")
    args.append(CASES)
    r = subprocess.run(args, cwd=str(BACKEND), env=env, capture_output=True,
                       text=True, timeout=180)
    got = json.loads(report.read_text()) if report.exists() else {}
    return r, got


def test_the_check_fires_and_names_every_shape(tmp_path):
    r, rep = _run(tmp_path, armed=True, cache=tmp_path / "cache")
    assert rep.get("armed") is True, (r.stdout[-2000:], r.stderr[-2000:])
    # the instrument fired: an unarmed hook would leave this empty and the
    # rest of this test would pass for the wrong reason
    assert rep["asserts"].get(HONEST) == 1, rep
    assert rep["no_code_under_test_ran"] == [BEFORE_CODE], rep
    assert sorted(rep["nothing_asserted"]) == sorted([NOTHING_ASSERTED,
                                                      SWALLOWED]), rep
    assert rep["did_not_run"] == [SKIPPED], rep
    assert sorted(rep["declared_nothing"]) == sorted([
        UNDECLARED, f"{CASES}/case_mixed.py::test_it_does_not_declare"]), rep
    # a skip is never folded into a pass, and the count of tests that
    # declared nothing is stated rather than swallowed
    assert "declared nothing: 2 test(s)" in r.stdout, r.stdout[-2000:]
    assert r.returncode == 1, "violations found, so the run must not exit 0"


def test_the_honest_test_is_not_accused(tmp_path):
    # the check is worthless if it cries wolf: this one calls the code and
    # asserts on it, so nothing may name it
    r, rep = _run(tmp_path, armed=True, cache=tmp_path / "cache")
    # an empty report would satisfy the loop below for the wrong reason, so
    # this one first proves there was something to accuse and it accused
    assert rep.get("armed") is True and rep.get("no_code_under_test_ran"), rep
    for bucket in ("no_code_under_test_ran", "nothing_asserted",
                   "did_not_run", "declared_nothing"):
        assert HONEST not in rep.get(bucket, []), (bucket, rep)


def test_an_unarmed_instrument_fails_instead_of_reporting_clean(tmp_path):
    # the exact failure this row exists to stop: a hook that never fires
    # reports nothing, and nothing looks like a clean suite
    r, rep = _run(tmp_path, armed=False, cache=tmp_path / "cache")
    assert rep.get("armed") is False, rep
    assert "THE INSTRUMENT DID NOT FIRE" in r.stdout, r.stdout[-2000:]
    assert r.returncode == 1, "an unarmed check must never exit 0"


def test_a_path_with_dotdot_is_the_same_file(tmp_path):
    # /backend/tests/../stick/x.py is the same file as /backend/stick/x.py.
    # Comparing raw filenames made the check report that the code under test
    # never ran, which is this row's own defect, so it is pinned.
    r, rep = _run(tmp_path, armed=True, cache=tmp_path / "cache")
    assert f"{CASES}/case_dotdot.py::test_it_runs_the_code_imported_through_a_dotdot_path" \
        not in rep["no_code_under_test_ran"], rep
    assert rep["asserts"].get(
        f"{CASES}/case_dotdot.py::test_it_runs_the_code_imported_through_a_dotdot_path") == 1, rep


def test_strict_accuses_only_the_file_that_opted_in(tmp_path):
    # file-by-file adoption: the mixed file has opted in by declaring one
    # target, so its undeclared test is a violation; a file that declares
    # nothing at all is never accused, however many tests it has
    r, rep = _run(tmp_path, armed=True, cache=tmp_path / "cache",
                  strict=f"{CASES}/case_mixed.py")
    assert rep.get("armed") is True, (r.stdout[-1500:], r.stderr[-1500:])
    assert rep["strict"] == [f"{CASES}/case_mixed.py::test_it_does_not_declare"], rep
    assert f"{CASES}/case_undeclared.py::test_it_declares_nothing" \
        not in rep["strict"], rep
    assert r.returncode == 1, r.stdout[-1500:]


def test_strict_can_name_a_file_that_must_declare(tmp_path):
    # the other half: a file that was supposed to opt in and did not
    r, rep = _run(tmp_path, armed=True, cache=tmp_path / "cache",
                  strict=f"{CASES}/case_undeclared.py")
    assert f"{CASES}/case_undeclared.py" in rep["strict"], rep
    assert "declared nothing while named" in r.stdout, r.stdout[-1500:]
    assert r.returncode == 1


def test_a_cache_from_an_unarmed_run_disarms_the_next_one(tmp_path):
    # pytest caches rewritten bytecode, so a run made before the hook was
    # armed keeps executing bytecode with no pass-hook call in it. This is
    # why every run above gets its own cache directory, and it is pinned
    # here rather than trusted: if this ever stops being true, the fresh
    # cache is harmless and this test says so instead of hiding it.
    cache = tmp_path / "shared-cache"
    first, _ = _run(tmp_path, armed=False, cache=cache)
    assert first.returncode == 1
    second, rep = _run(tmp_path, armed=True, cache=cache)
    if rep.get("armed") is True:
        pytest.skip("this pytest invalidates the rewritten cache on a config "
                    "change, so a stale cache cannot disarm a later run")
    assert "THE INSTRUMENT DID NOT FIRE" in second.stdout, second.stdout[-2000:]
