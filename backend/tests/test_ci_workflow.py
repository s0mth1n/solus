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
    must = tmp_path / "must.txt"
    must.write_text("")
    assert ci_compare.main(["x", str(junit), str(listed), "3",
                            str(must)]) == 1
    listed.write_text("tests/test_a.py::t1\ntests/test_b.py::t2\n")
    assert ci_compare.main(["x", str(junit), str(listed), "3",
                            str(must)]) == 0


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
    must = tmp_path / "must.txt"
    must.write_text("")
    assert ci_compare.main(["x", str(junit), str(listed), "2",
                            str(must)]) == 0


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
    # THE RULE, NOT THE WORDS IN IT (review 12-20). This assertion used to be
    # `"refs/heads/main" in cancel`, which the inverse expression satisfies
    # too: `github.ref == 'refs/heads/main'` cancels main and keeps branches,
    # and the old check stayed green on it. So the expression is evaluated for
    # two refs and the answers have to be the rule's: main is never cancelled,
    # a branch is.
    assert _cancels(cancel, "refs/heads/main") is False, (
        f"a push to main would be cancelled by {cancel!r}: main's run is the "
        "record the known-red list is re-recorded from")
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
    body = expression.strip()
    if body.startswith("${{") and body.endswith("}}"):
        body = body[3:-2].strip()
    if body in ("true", "false"):
        return body == "true"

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


# --- the tests that must actually run (#490, #493, #355) -------------------
#
# The compare step used to certify one thing: no red that is not on the
# known-red list. A skipped test is not red, so the two deploy rehearsals
# skipped for two days inside a file that read "1 passed, 1 skipped" and the
# step said nothing. These pin the second half: a listed test that did not run
# fails the step, whatever the reason, and the reason is printed.

ROLLBACK = ("tests/test_rollback_rehearsal.py::"
            "test_a_rollback_keeps_his_data_and_still_answers")
UPGRADE = ("tests/test_upgrade_rehearsal.py::"
           "test_an_existing_install_upgrades_and_keeps_his_data")


def _report(tmp_path, rollback_case):
    junit = tmp_path / "j.xml"
    junit.write_text('<testsuite>' + rollback_case
                     + '<testcase classname="tests.test_a" name="t1"/>'
                     '</testsuite>')
    listed = tmp_path / "k.txt"
    listed.write_text("")
    must = tmp_path / "must.txt"
    must.write_text(ROLLBACK + "\n")
    return junit, listed, must


def test_a_skipped_must_run_test_fails_the_step(tmp_path, capsys):
    """The rehearsal skipped with an honest reason, and the step that certifies
    the run says no and prints the reason. A skip is not a failure of the test
    and it is a failure of this step, which is the whole distinction."""
    junit, listed, must = _report(
        tmp_path,
        '<testcase classname="tests.test_rollback_rehearsal" '
        'name="test_a_rollback_keeps_his_data_and_still_answers">'
        '<skipped message="cannot install the old revision here: the ref '
        'rehearsal-old is not in /src"/></testcase>')
    assert ci_compare.main(["x", str(junit), str(listed), "2",
                            str(must)]) == 1
    out = capsys.readouterr().out
    assert "MUST RUN, BUT SKIPPED" in out, out
    assert "rehearsal-old is not in /src" in out, out


def test_a_must_run_test_absent_from_the_report_fails_the_step(tmp_path, capsys):
    """Absent is its own state (#355): a rename, a deleted file and a broken
    import all leave no case in the junit, and all three read as "nothing new
    failed" without this."""
    junit, listed, must = _report(
        tmp_path, '<testcase classname="tests.test_other" name="t9"/>')
    assert ci_compare.main(["x", str(junit), str(listed), "2",
                            str(must)]) == 1
    out = capsys.readouterr().out
    assert "MUST RUN, BUT ABSENT" in out, out
    assert ROLLBACK in out, out


def test_a_failed_must_run_test_fails_the_step(tmp_path, capsys):
    """A listed test that ran and failed is a red the known-red comparison
    already reports; it is still the gate's answer, and this says so in the
    must-run block too rather than only in the red list."""
    junit, listed, must = _report(
        tmp_path,
        '<testcase classname="tests.test_rollback_rehearsal" '
        'name="test_a_rollback_keeps_his_data_and_still_answers">'
        '<failure/></testcase>')
    assert ci_compare.main(["x", str(junit), str(listed), "2",
                            str(must)]) == 1
    out = capsys.readouterr().out
    assert "NEW FAILURE" in out, out
    assert "MUST RUN, BUT FAILED" in out, out


def test_a_whole_file_entry_counts_every_case_in_it(tmp_path, capsys):
    """`path::*` is what a module-level skip needs (#493): one line for 19
    tests, and it is not satisfied by the one case that happened to run."""
    junit = tmp_path / "j.xml"
    junit.write_text(
        '<testsuite>'
        '<testcase classname="tests.test_browser_ax" name="a"/>'
        '<testcase classname="tests.test_browser_ax" name="b">'
        '<skipped message="no Chrome on this box"/></testcase>'
        '<testcase classname="tests.test_other" name="c"/>'
        '</testsuite>')
    listed = tmp_path / "k.txt"
    listed.write_text("")
    must = tmp_path / "must.txt"
    must.write_text("tests/test_browser_ax.py::*\n")
    assert ci_compare.main(["x", str(junit), str(listed), "3",
                            str(must)]) == 1
    out = capsys.readouterr().out
    assert "MUST RUN, BUT SKIPPED: tests/test_browser_ax.py::*" in out, out
    assert "1 of 2 cases skipped: no Chrome on this box" in out, out


def test_a_missing_must_run_list_is_not_a_pass(tmp_path, capsys):
    """Could not check (#355's third outcome, the repo's 0/1/2 rule): a gate
    that cannot find the list of tests it must certify has certified nothing,
    and an empty list is the same sentence as "nothing must run"."""
    junit = tmp_path / "j.xml"
    junit.write_text('<testsuite><testcase classname="tests.test_a" name="t1"/>'
                     '<testcase classname="tests.test_a" name="t2"/>'
                     '</testsuite>')
    listed = tmp_path / "k.txt"
    listed.write_text("")
    assert ci_compare.main(["x", str(junit), str(listed), "2",
                            str(tmp_path / "no-such-must.txt")]) == 2
    out = capsys.readouterr().out
    assert "certifies nothing" in out, out


def test_every_must_run_entry_names_a_test_in_the_tree():
    """An entry that names a test nobody has certifies nothing either: it goes
    absent on every run, which is red, and the reader cannot tell a rename from
    a gate that never had the test. Checked here, where the reason is legible.
    """
    text = (ROOT / "backend" / "tests" / "ci_must_run.txt").read_text()
    entries = [ln.strip() for ln in text.splitlines()
               if ln.strip() and not ln.strip().startswith("#")]
    assert entries, "the must-run list is empty: nothing is certified"
    for entry in entries:
        path, _, name = entry.partition("::")
        f = ROOT / "backend" / path
        assert f.exists(), f"no such file: {path}"
        body = f.read_text()
        if name == "*":
            assert "def test_" in body, f"{path} has no tests to run"
        else:
            assert f"def {name}(" in body, f"{path} has no {name}"
    for entry in (ROLLBACK, UPGRADE):
        assert entry in entries, (
            f"{entry} is not on the must-run list: the rehearsals are the "
            "reason the list exists (#490)")
