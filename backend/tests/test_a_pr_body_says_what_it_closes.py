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


def test_a_closing_line_in_a_comment_would_not_count():
    """The body is what GitHub reads: a body with no closing line is refused
    even when the discussion says "Closes #N", which is the whole defect."""
    ok, why = C.verdict("Implements the thing.\n\n#65")
    assert not ok, why


def test_every_kind_of_closing_verb_is_accepted():
    for body in ("Closes #1", "closes #1", "Fixes #1", "fixed #1",
                 "Resolves #1", "resolved: #1"):
        ok, why = C.verdict(body)
        assert ok, (body, why)
