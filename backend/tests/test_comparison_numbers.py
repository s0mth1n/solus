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
    """The marker figures are derived, not typed: the count of markers and the
    count of rows that carry one. They are reported, not forced equal - a row
    may carry more than one marker, because each marker is a separate claim."""
    n = _nums()
    m = re.search(r"there are (\d+) claim markers across (\d+) rows", _doc())
    assert m, "the marker sentence is missing or changed shape"
    assert int(m.group(1)) == n["markers"], (
        f"the doc says {m.group(1)} markers, the file holds {n['markers']}")
    assert int(m.group(2)) == n["marker_rows"], (
        f"the doc says {m.group(2)} rows carry a marker, "
        f"{n['marker_rows']} do")
    assert n["markers"] >= n["marker_rows"], (
        "fewer markers than marked rows: a row's markers were miscounted")


def test_no_marker_is_orphaned_or_off_its_row():
    """A marker names the row it belongs to. One that names a row the table
    does not have, or sits on a different row than it names, is a claim
    attached to nothing, and it must not pass as evidence."""
    n = _nums()
    assert n["orphan_markers"] == [], (
        f"markers naming a row that is not in the table: {n['orphan_markers']}")
    assert n["markers_off_their_row"] == [], (
        f"markers sitting on a row they do not name: "
        f"{n['markers_off_their_row']}")


def test_a_marker_that_vanishes_is_a_red():
    """The property this file exists for: a marker cannot disappear without
    someone noticing. A rebuild that joins cells drops the HTML comment and
    leaves the row looking scored, so the count is compared to the file every
    run, and the per-kind totals have to add up to it as well - a marker whose
    body was destroyed but whose comment opener survived would otherwise read
    as a marker that still carries a claim."""
    doc = _doc()
    n = _nums()
    m = re.search(r"there are (\d+) claim markers across", doc)
    assert m, "the marker sentence is missing or changed shape"
    assert int(m.group(1)) == n["markers"], (
        f"a marker was added or dropped without the sentence: the doc says "
        f"{m.group(1)}, the file holds {n['markers']}")
    empty = [b.strip()[:40] for b in re.findall(r"<!--claim:(.*?)-->", doc)
             if not any(A.markers_of("<!--claim:%s-->" % b)[0].values())]
    assert empty == [], (
        f"markers whose body carries no claim any more: {empty}")


def test_the_weight_distribution_is_the_declared_one():
    """The headline recomputes from whatever weights the table carries, so a
    weight changed in one cell moves the score and stays self-consistent. The
    distribution is declared here so a silent change is a red, not a new
    score: 3 daily use, 2 useful, 1 minor, 0 irrelevant."""
    n = _nums()
    # row 62 (tool count and breadth) went to weight 0 on 12-17 by the
    # owner's ruling: we do not compete on the number of tools, and a count of
    # tools is not a behaviour. That is a re-score, not a silent edit, so the
    # distribution is declared here and the change is dated.
    # 12-19: the declaration read 0: 26 against a table that has carried 34
    # weight-0 rows since at least e473822e - the declaration was stale,
    # not the table, and the eight extra rows were re-scored 0 in earlier
    # passes by the owner's rulings (row 62 is the dated example above).
    # Declared here so the next change is still a red.
    assert n["weights"] == {3: 35, 2: 48, 1: 23, 0: 34}, n["weights"]


def test_an_unreadable_verdict_refuses_rather_than_scoring():
    """A verdict word the board cannot read used to drop the row out of the
    denominator without a word, which made the score look better by hiding a
    gap. Row 51 read "Behind" on 12-17 and the weight fell 224 to 221. The
    figures must refuse loudly instead."""
    doc = _doc()
    line = next(l for l in doc.splitlines()
                if l.startswith("| 132 |") and "| Tie |" in l)
    broken = doc.replace(line, line.replace("| Tie |", "| Behind |", 1), 1)
    try:
        A.document_numbers(broken)
    except ValueError as e:
        assert "row 132" in str(e) and "Behind" in str(e), str(e)
        return
    raise AssertionError("an unreadable verdict scored instead of refusing")


def test_a_cell_states_the_verdict_the_row_carries():
    """The verdict is the token the score is made of, and nothing checked that
    the prose describing a cell agrees with it.

    On 12-17 a merge kept main's row 89 cell - verdict Tie - while the note had
    already been rewritten to say "the verdict is Hermes ahead", and the head
    went to integration carrying 55.1 for a tree that computes 54.5. The row
    count was right, the headline matched the table, and every guard was green
    because a verdict word is invisible to all of them. So: if a row's prose
    states a verdict, the cell must carry it.
    """
    doc = _doc()
    bad = []
    for r in A.rows_of(doc):
        verdict = r[5].strip()
        prose = " ".join([r[2], r[3], r[7]])
        for m in re.finditer(
                r"(?:the\s+)?verdict\s+(?:is|becomes|stays|moves\s+to|"
                r"remains)\s+(?:a\s+|the\s+)?"
                r"(Tie|Solus ahead|[A-Z][A-Za-z]+ ahead)", prose):
            stated = m.group(1)
            if stated.lower() != verdict.lower():
                bad.append((r[0], stated, verdict))
    assert not bad, (
        "rows whose prose states a verdict the cell does not carry: "
        + ", ".join(f"row {n} says {s!r} and carries {v!r}" for n, s, v in bad))
