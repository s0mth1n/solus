"""The board-counts checker: it reds on a typed number, and refuses a row.

The rule this file serves (owner, 12-20) is that the counts on
docs/COMPARISON.md are computed from its rows and never edited by hand. The
check itself runs in CI against the real document (`.github/workflows/ci.yml`,
the "board" job); these tests exercise the checker on a small document built
here, so a red says the checker is broken rather than that the board is.

A CHECK THAT CANNOT FAIL IS NOT A CHECK. The last test in this file changes
one number in the fixture and asserts the checker notices, which is the only
thing that makes the other assertions mean anything.
"""
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import board_counts as B  # noqa: E402
import score_audit as A  # noqa: E402

AT = "deadbee"


def _fixture(points="1.0", weight="2", scored="1", rows="2", evidence="1",
             markers="1", marker_rows="1", break_row=False):
    """A two-row matrix and the sentences that describe it, in the real shape."""
    r1 = ("| 1 | Feature one | built and tested | a peer | comparable | "
          "Tie | 2 useful. | a note | D <!--claim: row_1 | code=x.py::f | "
          "test=t.py::g --> |")
    r2 = ("| 2 | Feature two | not built | a peer | not comparable | "
          "Not comparable | 0 not relevant. | a note | D |")
    if break_row:
        r1 = r1[:-2] + "| an extra cell |"
    head = ("| # | Feature | Stick | Best other (evidence) | Instinct | "
            "Verdict | Fit for Stick | Gap and fix | Ev |")
    sep = "|---|---|---|---|---|---|---|---|---|"
    doc = [
        "# The board", "",
        f"the board carries {rows} rows, {scored} of them scored", "",
        f"**{points} points of a possible {weight}, across {scored} scored "
        f"rows** (score 50.0 out of 100; dated)", "",
        f"**{evidence} of the {scored} scored rows name their evidence**", "",
        f"there are {markers} claim markers across {marker_rows} rows", "",
        head, sep, r1, r2, "",
    ]
    try:
        rows_parsed = A.rows_of("\n".join(doc))
    except ValueError:
        # the break_row fixture is deliberately unreadable: rows_of refuses it
        # (12-19), which is the point of that test, and no parsed rows are
        # needed to write the document the checker is handed.
        rows_parsed = []
    raw = {}
    for line in doc:
        c = A.cells(line)
        if len(c) == A.COLS and c[0].isdigit():
            raw.setdefault(c[0], line)
    doc.append(A.completion_sentence(rows_parsed, raw, at=AT))
    return "\n".join(doc)


def test_the_fixture_agrees_with_itself():
    """Without this, every other test here could pass on a checker that always
    reports a disagreement."""
    assert B.check(_fixture()) == []


def test_a_number_changed_by_hand_is_a_red():
    """The rule's whole point: the headline says 1.5 where the rows compute 1.0
    and the check says so, naming the figure and both numbers."""
    bad = B.check(_fixture(points="1.5"))
    assert any("points" in line for line in bad), bad
    assert any("1.5" in line and "1.0" in line for line in bad), bad


def test_a_row_count_typed_wrong_is_a_red():
    bad = B.check(_fixture(rows="3"))
    assert any("rows" in line for line in bad), bad


def test_a_marker_count_typed_wrong_is_a_red():
    bad = B.check(_fixture(markers="7"))
    assert any("markers" in line for line in bad), bad


def test_a_row_that_is_not_nine_cells_refuses_rather_than_counting():
    """Row 144's stray pipe left the matrix without a word and the totals still
    closed. The checker refuses and names the row instead."""
    with pytest.raises(B.CannotCompute) as e:
        B.check(_fixture(break_row=True))
    assert "row 1" in str(e.value) and "cells" in str(e.value)


def test_a_missing_sentence_refuses_rather_than_passing():
    doc = _fixture()
    line = next(l for l in doc.splitlines() if "points of a possible" in l)
    with pytest.raises(B.CannotCompute) as e:
        B.check(doc.replace(line, "the headline is gone", 1))
    assert "headline" in str(e.value)


def test_the_check_says_how_much_it_compared():
    """A check that scans nothing reports agreement. The figures it compares
    are enumerated here so a rewrite that quietly stops comparing one is red."""
    f = B.figures(_fixture())
    assert set(f["computed"]) == {
        "points", "weight", "scored", "score", "rows", "rows_scored",
        "evidence", "evidence_of", "markers", "marker_rows",
        "completion_built", "completion_of", "completion_at"}


def test_the_exit_code_says_which_of_the_three_things_happened():
    """0 agrees, 1 disagrees, 2 could not compute - and 2 is not a pass."""
    assert B.main([_write(_fixture())]) == 0
    assert B.main([_write(_fixture(points="9.9"))]) == 1
    assert B.main([_write(_fixture(break_row=True))]) == 2


def _write(doc):
    path = os.path.join(os.environ.get("TMPDIR", "/tmp"),
                        "board_counts_fixture.md")
    open(path, "w", encoding="utf-8").write(doc)
    return path
