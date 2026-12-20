"""The PR-body check, and the shape it exists for (12-19).

Four issues stayed open behind merged PRs in one night because the "Closes #N"
line lived in a comment. GitHub closes from the body, so a fix that lands with
its closing line in a comment leaves the issue open for somebody to sweep by
hand.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import pr_body_check as C  # noqa: E402


def test_a_body_that_closes_its_issue_passes():
    ok, why = C.verdict("Fixes the router. Closes #65")
    assert ok, why


def test_a_body_that_names_an_issue_and_closes_nothing_is_refused():
    ok, why = C.verdict("Fixes the router. See #65 for the report.")
    assert not ok
    assert "#65" in why
    assert "Closes #N" in why


def test_a_refs_line_is_a_deliberate_link_not_a_forgotten_close():
    ok, why = C.verdict("Part of the board work. Refs #74")
    assert ok, why


def test_a_body_with_no_issue_number_passes():
    ok, why = C.verdict("docs: tighten the handoff section")
    assert ok, why


def test_a_claim_with_no_closing_line_is_the_orphan_shape():
    """The body is what GitHub reads. A body that says it fixes something and
    names the issue, with the closing line living in the discussion, is
    exactly the shape that left four issues open in one night."""
    ok, why = C.verdict("This fixes the router.\n\n#65")
    assert not ok, why
    assert "Closes #N" in why


def test_a_body_that_only_discusses_an_issue_is_not_refused():
    """THE FIRST CUT WAS TOO WIDE (12-19): firing on any body that named an
    issue refused 16 of 47 open PRs, several of them correct - a body that
    explains a decision ("#57 is closed as not reproducing") names the issue
    and closes nothing. A discussion is not an orphan."""
    ok, why = C.verdict(
        "The burst shape holds. #57 was filed from a live observation and "
        "there is no duplicate, so #57 is closed as not reproducing.")
    assert ok, why


def test_every_kind_of_closing_verb_is_accepted():
    for body in ("Closes #1", "closes #1", "Fixes #1", "fixed #1",
                 "Resolves #1", "resolved: #1"):
        ok, why = C.verdict(body)
        assert ok, (body, why)


def test_a_sentence_about_another_pr_is_not_a_claim():
    """THE SECOND FALSE POSITIVE (12-19): "the first PR to touch them fixes it
    for everyone" is a sentence about a hypothetical PR, and a check that reads
    any "fixes it" as a claim refuses correct bodies. The claim has to be the
    PR speaking - at the start of a line, or as "this PR fixes the..."."""
    ok, why = C.verdict(
        "The note is for whoever hits this next. It is not local: those two "
        "lines are the whole repair, and the first PR to touch them fixes it "
        "for everyone. See #213 for the fix.")
    assert ok, why
