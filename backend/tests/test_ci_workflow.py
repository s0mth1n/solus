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
    # shard_gate.py is the gate's entry point now: it asserts every shard
    # reported and then calls ci_compare over the union (#101).
    for needle in ("pull_request", "docs-check.sh", "pytest", "shard_gate.py",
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


def test_a_sharded_run_is_compared_over_the_union_and_a_missing_shard_cannot_pass(tmp_path):
    """#101: the gate reads every shard's report, and a shard that did not run
    is a red rather than a smaller suite.

    Bites: drop the missing-report check and a run with one shard absent
    compares "no new failures" over the rest, which is the false green the
    floor already exists to stop.
    """
    import ci_compare

    a = tmp_path / "junit-1.xml"
    b = tmp_path / "junit-2.xml"
    a.write_text('<testsuite><testcase classname="tests.test_a" name="t1"/>'
                 '<testcase classname="tests.test_a" name="t2">'
                 '<failure/></testcase></testsuite>')
    b.write_text('<testsuite><testcase classname="tests.test_b" name="t1"/>'
                 '<testcase classname="tests.test_b" name="t2"/></testsuite>')
    listed = tmp_path / "k.txt"
    listed.write_text("tests/test_a.py::t2\n")
    both = f"{a},{b}"
    assert ci_compare.main(["x", both, str(listed), "4"]) == 0
    gone = f"{a},{tmp_path / 'junit-9.xml'}"
    assert ci_compare.main(["x", gone, str(listed), "4"]) == 2


def test_the_shards_cover_every_test_file_once_and_are_balanced_by_runtime():
    """#101: the split is the whole suite, once, and no shard is the slow one.

    Bites: shard by file count and tests/test_fixes.py (629s of 5,357s) lands
    in one shard and `max(loads) <= min(loads) * 1.15` fails; drop a file from
    the assignment and the union check fails.
    """
    import shard

    files = shard.test_files()
    plan = shard.load_plan(shard.PLAN)
    shards = shard.split(files, plan, 6)
    flat = [f for s in shards for f in s]
    assert sorted(flat) == sorted(files), (
        "a test file is in no shard or in two: the union of the shards must be "
        "the suite")
    w = shard.weights(files, plan)
    loads = [sum(w[f] for f in s) for s in shards]
    assert max(loads) <= min(loads) * 1.15, (
        f"the shards are not balanced by runtime: {[round(x) for x in loads]}")


def test_the_tests_job_is_sharded_and_the_gate_compares_the_union():
    """#101: a matrix of shards, and one job that compares all their reports.

    Bites: delete the gate job and nothing compares the shards together, so a
    shard's reds reach no verdict at all; set one shard and the matrix
    assertion fails.
    """
    import yaml

    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    tests = wf["jobs"]["tests"]
    shards = ((tests.get("strategy") or {}).get("matrix") or {}).get("shard") or []
    assert len(shards) >= 4, f"the suite is not sharded: {shards!r}"
    gate = wf["jobs"].get("gate")
    assert gate, "no gate job: nothing compares the shards' reports together"
    uses = [str(s.get("uses", "")) for s in gate["steps"]]
    assert any(u.startswith("actions/download-artifact") for u in uses), uses
    assert "shard_gate.py" in str(gate["steps"]), gate["steps"]


def test_the_gate_reds_when_one_shard_report_is_missing(tmp_path):
    """#101, the union gate: six reports are compared as one suite, and the
    fifth of six is a red rather than a smaller suite.

    Bites: replace the count check with "glob whatever is there" and deleting
    one report still passes - which is the false green the gate exists for.
    """
    import shard_gate

    known = tmp_path / "k.txt"
    known.write_text("")
    d = tmp_path / "shard-junit"
    d.mkdir()
    for i in range(1, 7):
        (d / f"junit-{i}.xml").write_text(
            f'<testsuite><testcase classname="tests.test_{i}" name="t"/></testsuite>')
    # six reports, no reds: the run is judged
    assert shard_gate.main(["x", str(d), "6", str(known), "6"]) == 0
    # a new failure in one shard: judged, and it fails
    (d / "junit-3.xml").write_text(
        '<testsuite><testcase classname="tests.test_3" name="t">'
        '<failure/></testcase></testsuite>')
    assert shard_gate.main(["x", str(d), "6", str(known), "6"]) == 1
    # a shard that did not report: refused, not compared
    (d / "junit-6.xml").unlink()
    assert shard_gate.main(["x", str(d), "6", str(known), "6"]) == 2
