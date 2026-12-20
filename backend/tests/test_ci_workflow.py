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


def test_a_superseded_push_cancels_its_run_and_main_never_does():
    """#101, the cancel lever: a second push to a branch cancels the run the
    first one started instead of queueing behind it, and main is exempt.

    Bites three ways, each watched:
    - delete the `concurrency` block: the group lookup is None and the first
      assertion fails;
    - set `cancel-in-progress: true`: the main exemption is gone and the last
      assertion fails;
    - key the group on the workflow alone (no `github.ref`): two branches
      would share one group, so a push on one cancels a run on the other, and
      the group assertion fails.
    """
    import yaml

    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    conc = wf.get("concurrency")
    assert conc, ("the workflow has no concurrency block: every push starts a "
                  "run that nothing cancels")
    group = str(conc.get("group") or "")
    assert "github.ref" in group, (
        f"the concurrency group does not name the ref ({group!r}): branches "
        "would share one slot and cancel each other's runs")
    cancel = str(conc.get("cancel-in-progress") or "")
    assert "refs/heads/main" in cancel, (
        f"cancel-in-progress does not exempt main ({cancel!r}): a push to main "
        "would cancel the run the known-red list is recorded from")
