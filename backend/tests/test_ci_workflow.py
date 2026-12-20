"""The CI workflow runs the docs check and the suite, and fails only on a new
failure (BACKLOG, the workflow item). Deleting a job reds this."""
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import ci_compare  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def test_the_workflow_has_the_docs_and_test_jobs():
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    for needle in ("pull_request", "docs-check.sh", "pytest", "ci_compare.py",
                   "ci_known_red.txt"):
        assert needle in text, needle


def test_a_new_failure_fails_and_a_known_one_does_not(tmp_path):
    junit = tmp_path / "j.xml"
    junit.write_text(
        '<testsuite><testcase classname="tests.test_a" name="t1">'
        '<failure/></testcase><testcase classname="tests.test_b" name="t2">'
        '<failure/></testcase><testcase classname="tests.test_c" name="t3"/>'
        '</testsuite>')
    listed = tmp_path / "k.txt"
    listed.write_text("# box reds\ntests/test_a.py::t1\n")
    # the comparison itself, with the floor set to this report's size: the
    # floor is a separate claim and has its own test below
    assert ci_compare.main(["x", str(junit), str(listed), "3"]) == 1
    listed.write_text("tests/test_a.py::t1\ntests/test_b.py::t2\n")
    assert ci_compare.main(["x", str(junit), str(listed), "3"]) == 0


def test_a_report_below_the_floor_cannot_pass(tmp_path):
    """A compare step that passes on a report with three tests in it proves
    nothing ran: the floor is what makes "no new failures" mean "the suite
    ran and had no new failures" (12-19)."""
    junit = tmp_path / "j.xml"
    junit.write_text(
        '<testsuite><testcase classname="tests.test_a" name="t1"/>'
        '</testsuite>')
    listed = tmp_path / "k.txt"
    listed.write_text("")
    assert ci_compare.main(["x", str(junit), str(listed)]) == 2


def test_a_report_at_the_floor_is_compared(tmp_path):
    """The floor is a minimum, not a target: a report with exactly the floor
    many cases is compared like any other."""
    junit = tmp_path / "j.xml"
    junit.write_text(
        '<testsuite>'
        '<testcase classname="tests.test_a" name="t1"/>'
        '<testcase classname="tests.test_a" name="t2"/>'
        '</testsuite>')
    listed = tmp_path / "k.txt"
    listed.write_text("")
    assert ci_compare.main(["x", str(junit), str(listed), "2"]) == 0


def test_the_install_is_cached_and_the_key_names_every_requirements_file():
    """#101, the cache lever: a pip cache whose key covers both requirements
    files, in both jobs that install.

    Bites: drop `requirements-dev.txt` from the tests job's key and that job
    serves a cache built before a dev pin moved, so a new dependency is
    silently missing; drop a cache step and the assertion that both jobs carry
    one fails.
    """
    import yaml

    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())

    def cache_keys(job):
        steps = (wf["jobs"][job].get("steps") or [])
        return [str((s.get("with") or {}).get("key") or "")
                for s in steps
                if str(s.get("uses", "")).startswith("actions/cache")]

    for job in ("docs", "tests"):
        keys = cache_keys(job)
        assert keys, f"the {job} job installs and has no pip cache"
        key = keys[0]
        assert "hashFiles(" in key, f"{job} cache key does not hash a file: {key!r}"
        assert "requirements.txt" in key, f"{job} cache key ignores requirements.txt: {key!r}"
    tests_key = cache_keys("tests")[0]
    assert "requirements-dev.txt" in tests_key, (
        f"the tests job's cache key does not name requirements-dev.txt: {tests_key!r}")
