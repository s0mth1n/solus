"""One test that never returns must not hold the job (12-20, #299).

The suite step ran `pytest -q -n 4 -p no:randomly` with no per-test timeout.
pytest-timeout was installed and nothing set it, so a test that hangs held the
whole job until its own 90-minute limit, and the run ended with no junit at
all: ci_compare could only say "the suite did not run". The flag is the whole
fix, and a flag is the kind of thing a later edit drops silently - so it is
pinned here rather than in a comment.
"""
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
WORKFLOW = os.path.join(REPO, ".github", "workflows", "ci.yml")


def _workflow() -> str:
    with open(WORKFLOW, encoding="utf-8") as f:
        return f.read()


def _suite_line() -> str:
    """The pytest invocation, joined across its backslash continuations."""
    joined = re.sub(r"\\\n\s*", " ", _workflow())
    for line in joined.splitlines():
        if "-m pytest" in line:
            return line
    raise AssertionError("no pytest invocation in " + WORKFLOW)


def _timeout_seconds() -> int:
    m = re.search(r"--timeout=(\d+)", _suite_line())
    assert m, _suite_line()
    return int(m.group(1))


def test_the_suite_step_carries_a_per_test_timeout():
    line = _suite_line()
    assert "--timeout=" in line, line
    assert "--timeout-method=" in line, line


def test_the_timeout_clears_the_slowest_real_test_and_stays_under_the_job_limit():
    """A timeout near a minute would red the slow tests and we would be back to
    a red run whose cause is slowness.

    The slowest real tests measured on a one-core box under xdist are the two
    score-audit probes at 80s and 82s (12-20), and the deploy rehearsal is
    slower still on a loaded runner; the job's own limit is 90 minutes, and a
    timeout above that would never fire.
    """
    t = _timeout_seconds()
    assert t >= 400, f"--timeout={t} is too close to the slowest real test (80-82s)"
    assert t < 90 * 60, f"--timeout={t} is not below the job's 90-minute limit"


def test_the_timeout_is_above_the_slowest_real_test_and_below_the_job():
    """A limit below the slowest real test reds a healthy run; one above the
    job's own limit can never fire and reads as protection it does not give."""
    line = _suite_line()
    m = re.search(r"--timeout=(\d+)", line)
    assert m, line
    assert 300 <= int(m.group(1)) <= 1800, line
    job = re.search(r"timeout-minutes:\s*(\d+)", _workflow())
    assert job, "the tests job has no timeout of its own"
    assert int(m.group(1)) < int(job.group(1)) * 60, line
