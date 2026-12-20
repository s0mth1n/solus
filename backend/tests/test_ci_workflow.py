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


def test_a_superseded_push_cancels_its_run_on_every_ref():
    """#101 and #351, the cancel lever: a second push cancels the run the first
    one started instead of queueing behind it - **on main too** (12-21).

    The main exemption is gone because sixteen merges in forty seconds started
    sixteen full suites at once and the newest sat pending behind them; the
    verdicts from that night measured the load, not the tree.

    Bites three ways, each watched:
    - delete the `concurrency` block: the group lookup is None and the first
      assertion fails;
    - restore `${{ github.ref != 'refs/heads/main' }}`: the main assertion
      fails while the branch assertion still holds - the old exemption, caught;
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
    # THE PARSED VALUE, not its spelling (review, #351): `true` in YAML comes
    # back as the boolean, and stringifying it gives "True", which the reader
    # below would refuse - the check has to read what the file means.
    cancel = conc.get("cancel-in-progress")
    # THE RULE, NOT THE WORDS IN IT (review 12-20), AND THE RULE CHANGED
    # (#351, 12-21). The parsed value is evaluated for both refs and the
    # answers have to be the rule's: a superseded run is cancelled on main and
    # on a branch alike.
    assert _cancels(cancel, "refs/heads/main") is True, (
        f"a superseded push to main would NOT be cancelled by {cancel!r}: "
        "sixteen concurrent main suites is what made the night unreadable")
    assert _cancels(cancel, "refs/heads/topic") is True, (
        f"a superseded push on a branch would NOT be cancelled by {cancel!r}")


def _cancels(expression: str, ref: str) -> bool:
    """What `cancel-in-progress` evaluates to for one ref, without eval().

    The only shape the workflow uses is `github.ref != '<literal>'` (or its
    `==` twin), which is exactly the shape a reviewer would swap to test the
    rule, so that shape is what this reads. Anything else fails loudly rather
    than guessing: a test that cannot read the expression is not evidence
    about it.
    """
    if isinstance(expression, bool):
        return expression
    body = str(expression).strip()
    if body.startswith("${{") and body.endswith("}}"):
        body = body[3:-2].strip()
    if body.lower() in ("true", "false"):
        return body.lower() == "true"

    def value(side: str) -> str:
        side = side.strip()
        if side == "github.ref":
            return ref
        if len(side) >= 2 and side[0] == side[-1] and side[0] in "'\"":
            return side[1:-1]
        raise AssertionError(
            f"this test cannot read {side!r} in {expression!r}: it only reads "
            "github.ref compared with a quoted literal, which is the shape the "
            "workflow uses")

    for op in ("!=", "=="):
        if op in body:
            left, right = body.split(op, 1)
            same = value(left) == value(right)
            return (not same) if op == "!=" else same
    raise AssertionError(
        f"this test cannot read the condition in {expression!r}")
