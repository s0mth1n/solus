"""Every check says when it could not check.

Recurring #123: a check cannot tell "the thing is absent" from "I could not
look", and answers the same way for both. The result reads as green, and green
is the one answer nobody investigates. Every case in that issue was found by
somebody reading, not by a check.

This file is the part that makes "every check" a fact rather than a promise.
`backend/scripts/check_outcomes.json` lists every script in `backend/scripts/`
and `scripts/`, as a check with its three answers or as something else with a
reason. A script in neither list fails here, and so does a check whose third
outcome has no test behind it - so a new check cannot join the tree by being
written.

The three answers are the same in every check: 0 nothing to report, 1 a
finding, and its own code for "I never measured that". Where a script already
spends 2 on a bad command line (scripts/android_16kb_check.py), could-not-check
is 3 and its row says so.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
ROOT = os.path.dirname(BACKEND)
REGISTRY = os.path.join(BACKEND, "scripts", "check_outcomes.json")

sys.path.insert(0, os.path.join(BACKEND, "scripts"))


def registry() -> dict:
    with open(REGISTRY, encoding="utf-8") as fh:
        return json.load(fh)


def scripts_on_disk() -> set:
    """Every script in the two script directories, as the repo-relative path
    the registry uses."""
    out = set()
    for rel in ("backend/scripts", "scripts"):
        directory = os.path.join(ROOT, rel)
        for name in os.listdir(directory):
            if name.endswith((".py", ".sh")):
                out.add(f"{rel}/{name}")
    return out


def unclassified(scripts: set, reg: dict) -> list:
    """Scripts the registry says nothing about, sorted."""
    known = {row["script"] for row in reg["checks"]}
    known |= {row["script"] for row in reg["not_checks"]}
    return sorted(scripts - known)


def missing_proofs(reg: dict) -> list:
    """Rows whose proved_by is not a test that is in the tree."""
    out = []
    for row in reg["checks"]:
        node = row.get("proved_by") or ""
        path, _, name = node.partition("::")
        full = os.path.join(BACKEND, path)
        if not name or not os.path.isfile(full):
            out.append(row["script"])
            continue
        if f"def {name}(" not in open(full, encoding="utf-8").read():
            out.append(row["script"])
    return sorted(out)


def test_every_script_is_a_check_or_says_why_it_is_not():
    """The inventory is the whole point: a check nobody listed is a check
    nobody has asked to say when it could not look."""
    reg = registry()
    left = unclassified(scripts_on_disk(), reg)
    assert not left, (
        "these scripts are in neither `checks` nor `not_checks` in "
        f"backend/scripts/check_outcomes.json: {left}")


def test_a_script_nobody_classified_is_named():
    """The canfail: the guard above must fail for the reason it exists."""
    reg = registry()
    left = unclassified(scripts_on_disk() | {"backend/scripts/brand_new.py"},
                        reg)
    assert left == ["backend/scripts/brand_new.py"], left


def test_every_check_row_names_a_script_that_is_there():
    for row in registry()["checks"]:
        assert os.path.isfile(os.path.join(ROOT, row["script"])), row["script"]


def test_every_check_has_three_answers_and_they_are_not_the_same_code():
    for row in registry()["checks"]:
        got = row["outcomes"]
        assert set(got) == {"pass", "failed", "could_not_check"}, row["script"]
        assert got["pass"] == 0 and got["failed"] == 1, row["script"]
        assert got["could_not_check"] not in (0, 1), (
            f"{row['script']}: could-not-check has to be its own code, or a "
            "check that did not run exits like one that passed")
        assert row.get("cannot_look"), (
            f"{row['script']}: the row has to say what makes it unable to "
            "answer, or the next reader cannot test it")


def test_every_check_names_a_test_that_is_there():
    """A third outcome with no test is the same defect one level up: a row
    that reads as proof and proves nothing."""
    left = missing_proofs(registry())
    assert not left, (
        "these checks name a proved_by that is not a test in the tree: "
        f"{left}")


def test_a_check_whose_proof_is_not_there_is_named():
    """The canfail for the guard above."""
    reg = registry()
    broken = json.loads(json.dumps(reg))
    broken["checks"][0]["proved_by"] = "tests/test_nothing.py::test_nothing"
    assert missing_proofs(broken) == [broken["checks"][0]["script"]]


# --------------------------------------------------------------------------
# One test per check whose third outcome this branch added. Each drives the
# script the way a caller would, with the thing it needs taken away.


def test_a_pr_body_that_cannot_be_read_is_not_a_pass(tmp_path):
    """A body file that is not there was not judged, and "ok" would be a
    verdict on nothing - the CI job would report success for a PR whose body
    it never read."""
    import pr_body_check
    missing = str(tmp_path / "no-body.txt")
    assert pr_body_check.main(["pr_body_check.py", missing]) == 2


def test_a_doc_that_is_not_there_is_not_a_failed_claim():
    """docs_truth read a missing doc as a claim that failed. No claim in a
    document nobody opened was measured, and the two send a reader to
    different places."""
    import docs_truth
    assert docs_truth.main(["--doc", "docs/NOT-A-DOC.md"]) == 2


def test_a_false_claim_outranks_a_doc_that_could_not_be_read():
    """Both codes are non-zero, so no gate is fooled either way. What this
    pins is what a reader of the code alone learns: a run with a false claim
    and an unreadable doc says 1, because "could not check" would send them
    to a missing file and never mention that a claim is false."""
    import docs_truth
    unreadable = {"status": "unreadable"}
    assert docs_truth.exit_code([unreadable]) == 2
    assert docs_truth.exit_code([unreadable, {"status": "failed"}]) == 1
    assert docs_truth.exit_code([unreadable, {"status": "stale"}]) == 1
    assert docs_truth.exit_code([{"status": "checked"}]) == 0


def test_a_path_with_no_python_is_not_a_clean_tree(tmp_path):
    """dangling_names walked a path that was not there, found nothing, and
    said so as "0 dangling name(s)" with exit 0."""
    import dangling_names
    assert dangling_names.main([str(tmp_path)]) == 2


def test_a_tree_with_no_python_has_not_been_checked(tmp_path):
    """no_caller's definitions come only from files under the root, so a root
    with no files answered "every function has a caller"."""
    import no_caller
    assert no_caller.main([str(tmp_path)]) == 2


def test_a_scan_that_read_nothing_is_not_clean(tmp_path, monkeypatch):
    """The privacy scan printed "0 files, 0 findings - clean" for a directory
    with nothing in it, and that sentence is what a publish step cites."""
    import secrets_scan
    monkeypatch.setattr(sys, "argv", ["secrets_scan.py", "--dir", str(tmp_path)])
    assert secrets_scan.main() == 2


def test_an_env_file_that_cannot_be_read_is_not_a_clean_scan(tmp_path,
                                                             monkeypatch):
    """The exact values the scan hunts for live in a private env file. If that
    file cannot be read, the hunt did not happen."""
    import secrets_scan
    monkeypatch.setattr(sys, "argv",
                        ["secrets_scan.py", "--env-file",
                         str(tmp_path / "no.env")])
    assert secrets_scan.main() == 2


def test_a_commit_that_does_not_resolve_is_not_nothing_to_run():
    """tests_for_changes read git's empty stdout as "no package modules
    changed", which is the same sentence as "run no tests"."""
    import tests_for_changes
    assert tests_for_changes.main(["--since", "not-a-commit"]) == 2


def test_no_argument_at_all_is_not_nothing_to_run():
    """The same sentence one level up: a caller who said nothing about what
    changed was answered as though nothing had."""
    import tests_for_changes
    assert tests_for_changes.main([]) == 2


def test_a_board_sentence_that_changed_shape_is_not_rewritten(tmp_path,
                                                              monkeypatch):
    """score_audit rewrites the completion sentence in place. When the
    sentence it looks for is not there, it must refuse rather than write a
    board it did not read."""
    import score_audit
    doc = tmp_path / "COMPARISON.md"
    doc.write_text("| a | table |\n|---|---|\n| 1 | nothing to do with the "
                   "board |\n", encoding="utf-8")
    monkeypatch.setattr(score_audit, "DOC", str(doc))
    monkeypatch.setattr(sys, "argv", ["score_audit.py", "--completion"])
    assert score_audit.main() == 2
    assert "nothing to do with the board" in doc.read_text(encoding="utf-8"), (
        "it wrote the document it said it could not read")
