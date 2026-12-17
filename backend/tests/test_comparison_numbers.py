"""Every figure docs/COMPARISON.md states, compared to its own table.

The failure this file exists to prevent is not a wrong score, it is a score
sentence that stopped describing the table underneath it: the headline read
122.5 points of 227 across 106 rows while the table scored 121.5 of 225 across
105, the marker count was a hand-typed constant whose comment recorded its own
history (53) against a file that held 54, and the evidence sentence said "44 of
the 106" while 48 of the 105 scored rows carry a marker. None of it failed,
because nothing compared a sentence to the table.

Each test parses the sentence and recomputes from the rows. The model is
test_the_headline_agrees_with_the_table in test_score_audit.py, which is why
that one is not repeated here.
"""
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "scripts"))

import score_audit as A  # noqa: E402

DOC = os.path.join(os.path.dirname(__file__), "..", "..",
                   "docs", "COMPARISON.md")


def _doc() -> str:
    return open(DOC, encoding="utf-8").read()


def _nums() -> dict:
    return A.document_numbers(_doc())


def test_the_board_row_count_is_the_table_row_count():
    """"the board carries N rows, M of them scored" - both from the rows."""
    n = _nums()
    m = re.search(r"the board carries (\d+) rows, (\d+) of them scored", _doc())
    assert m, "the row-count sentence is missing or changed shape"
    assert int(m.group(1)) == n["rows"], (
        f"the doc says {m.group(1)} rows, the table has {n['rows']}")
    assert int(m.group(2)) == n["scored"], (
        f"the doc says {m.group(2)} scored rows, the table scores "
        f"{n['scored']}")


def test_the_evidence_sentence_counts_the_rows_that_carry_a_marker():
    """"N of the M scored rows name their evidence" - N is the scored rows
    that carry a claim marker, M is the scored rows."""
    n = _nums()
    m = re.search(r"\*\*(\d+) of the (\d+) scored rows name their evidence",
                  _doc())
    assert m, "the evidence sentence is missing or changed shape"
    assert int(m.group(1)) == n["scored_with_marker"], (
        f"the doc says {m.group(1)} scored rows carry a marker, "
        f"{n['scored_with_marker']} do")
    assert int(m.group(2)) == n["scored"], (
        f"the doc says {m.group(2)} scored rows, the table scores "
        f"{n['scored']}")


def test_the_marker_sentence_counts_the_markers_in_the_file():
    """The marker figure is derived, not typed: 53 markers, one per row, 5 of
    them on rows that carry no weight."""
    n = _nums()
    m = re.search(r"there are (\d+) claim markers, one per row", _doc())
    assert m, "the marker sentence is missing or changed shape"
    assert int(m.group(1)) == n["markers"], (
        f"the doc says {m.group(1)} markers, the file holds {n['markers']}")
    assert int(m.group(1)) == n["marker_rows"], (
        f"the doc says {m.group(1)} markers on as many rows, "
        f"{n['marker_rows']} rows carry one")
    assert n["markers"] == n["marker_rows"], (
        "a row carries more than one marker, and the sentence says one per row")
    assert (n["marker_rows"] - n["scored_with_marker"]
            == n["markers_on_unscored"]), (
        "the unscored markers are not what the sentence accounts for")


def test_the_weight_distribution_is_the_declared_one():
    """The headline recomputes from whatever weights the table carries, so a
    weight changed in one cell moves the score and stays self-consistent. The
    distribution is declared here so a silent change is a red, not a new
    score: 3 daily use, 2 useful, 1 minor, 0 irrelevant."""
    n = _nums()
    assert n["weights"] == {3: 37, 2: 47, 1: 22, 0: 25}, n["weights"]
