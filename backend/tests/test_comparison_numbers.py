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

import pytest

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
    # 12-19: rows 141 and 143 (weight 2) and 142 (weight 1) added by the peer
    # currency check, so 2: 48 -> 50 and 1: 23 -> 24; row 144 (weight 2)
    # from the OpenMausBot re-read the same day, so 2: 50 -> 51.
    assert n["weights"] == {3: 35, 2: 51, 1: 24, 0: 34}, n["weights"]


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
                r"(Tie|Stick ahead|[A-Z][A-Za-z]+ ahead)", prose):
            stated = m.group(1)
            if stated.lower() != verdict.lower():
                bad.append((r[0], stated, verdict))
    assert not bad, (
        "rows whose prose states a verdict the cell does not carry: "
        + ", ".join(f"row {n} says {s!r} and carries {v!r}" for n, s, v in bad))


def test_the_completion_count_is_the_table_s():
    """"85 of the 118 rows Stick is supposed to do are built with a test
    named" - every figure in that sentence, recomputed from the rows.

    THE SCORE IS NOT A COMPLETION COUNT (main 12-19). The weighted figure
    moves only when a verdict moves, so a row that went from nothing to built
    and tested while it stayed level with a peer moved the score by zero, and
    "how much is complete" looked frozen at 55.6. This sentence is the count
    that moves, and it is checked here for the same reason every other figure
    on the board is: a sentence that stops describing the table underneath it
    fails silently.
    """
    doc = _doc()
    rows = A.rows_of(doc)
    raw = {}
    for line in doc.splitlines():
        c = A.cells(line)
        if len(c) == 9 and c[0].isdigit():
            raw[c[0]] = line
    c = A.completion(rows, raw)
    m = re.search(r"(\d+) of the (\d+) rows Stick is supposed to do are built "
                  r"with a test named", doc)
    assert m, "the completion sentence is missing or changed shape"
    assert int(m.group(1)) == c["built_pinned"], (m.group(1), c)
    assert int(m.group(2)) == c["considered"], (m.group(2), c)
    assert int(re.search(r"(\d+) more are built with no test named", doc)
               .group(1)) == c["built_unpinned"], c
    assert int(re.search(r"(\d+) carry no evidence at all", doc)
               .group(1)) == c["no_evidence"], c
    # 12-19: the sentence counts the rows that say not built (rows 141-143
    # carry missing=), where it used to read "none" whatever the table held
    nb = re.search(r"and (\d+|none) of the (\d+) says? the thing is not built",
                   doc)
    assert nb, "the not-built clause is missing or changed shape"
    assert int(nb.group(2)) == c["considered"], c
    assert (0 if nb.group(1) == "none" else int(nb.group(1))) \
        == c["not_built"], c
    assert int(re.search(r"The (\d+) rows whose Fit cell reads", doc)
               .group(1)) == c["set_aside"], c
    assert int(re.search(r"(\d+) of those do say the thing is not built", doc)
               .group(1)) == c["set_aside_not_built"], c


def test_a_row_that_gains_a_test_moves_the_completion_count():
    """The property the number exists for: the count changes when work lands
    even though the verdict, and so the score, does not."""
    doc = _doc()
    rows = A.rows_of(doc)
    raw = {}
    for line in doc.splitlines():
        c = A.cells(line)
        if len(c) == 9 and c[0].isdigit():
            raw[c[0]] = line
    before = A.completion(rows, raw)
    # a row that is built with no test named gains one; its verdict stays
    # the row has to name code with no test - that is the row the docstring
    # describes, "built with no test named". A row whose only marker is a test
    # cannot gain one: appending a second test to it leaves the row with no
    # code named, so the count does not move and this property cannot be
    # shown on it (row 85 was the first such row, 12-19).
    def scored(r):
        return not (r[A.FIT] or "").strip().lower().startswith("0 not relevant")
    target = next((r[0] for r in rows if scored(r)
                   and any((m.get("code") or m.get("stub")) and not m.get("test")
                           for m in A.markers_of(raw[r[0]]))), None)
    if target is None:
        # THE POOL CAN RUN DRY (12-19): row 87 was the last scored row naming
        # code with no test, so once it gained one there was no row left to
        # show the property on and next() raised. The property does not depend
        # on such a row existing: take a pinned row, remove the tests from its
        # marker to make it "built with no test named", and give one back. The
        # row has to carry one marker, because a test only pins code named in
        # the same marker.
        target = next(r[0] for r in rows if scored(r)
                      and raw[r[0]].count("<!--claim:") == 1
                      and any((m.get("code") or m.get("stub")) and m.get("test")
                              for m in A.markers_of(raw[r[0]])))
        stripped = re.sub(r"\s*\\?\|\s*test=[^|]*?(?=\s*(?:\\?\||-->))", "",
                          raw[target])
        assert stripped != raw[target] and "test=" not in stripped.split(
            "<!--claim:")[-1], stripped
        raw = dict(raw, **{target: stripped})
        before = A.completion(rows, raw)
    line = raw[target]
    i = line.rindex("-->")
    gained = (line[:i].rstrip() + " | test=tests/test_score_audit.py -->"
              + line[i + 3:])
    raw2 = dict(raw, **{target: gained})
    after = A.completion(rows, raw2)
    assert after["built_pinned"] == before["built_pinned"] + 1, (target, before, after)
    assert after["built_unpinned"] == before["built_unpinned"] - 1
    # and the weighted score is untouched by that edit
    assert sum(A.weight_of(r[A.FIT]) or 0 for r in rows) == 231


def _git(*args: str):
    import subprocess
    return subprocess.run(["git", "-C", A.REPO, *args], capture_output=True,
                          text=True)


def _in_this_clone(rev: str) -> bool:
    return _git("cat-file", "-e", f"{rev}^{{commit}}").returncode == 0


def _shallow() -> bool:
    return (_git("rev-parse", "--is-shallow-repository").stdout.strip()
            == "true")


def _completion_at(rev: str):
    """The completion figures from the table as it stood at a commit.

    A SHALLOW CLONE IS NOT A MISSING DOCUMENT (main 12-20). The checkout is
    one commit deep by default, so `git show <sha>:docs/COMPARISON.md` exits
    128 for a commit that is a real ancestor, and the failure said "no
    docs/COMPARISON.md at c22426aad" - blaming the document for a fact about
    the clone. The two are told apart here: a full clone that lacks the commit
    is a red (the sentence names a commit the tree does not contain), and a
    shallow clone skips with the reason, because nothing in it can answer.
    The CI job checks out the history this test needs.
    """
    if not _in_this_clone(rev):
        if _shallow():
            pytest.skip(f"this clone does not carry {rev}: a shallow "
                        "checkout cannot check the commit the sentence names, "
                        "and the tests job fetches the history for it "
                        "(fetch-depth: 0)")
        raise AssertionError(f"the sentence names {rev}, which this tree does "
                             "not contain")
    out = _git("show", f"{rev}:docs/COMPARISON.md")
    assert out.returncode == 0, f"no docs/COMPARISON.md at {rev}"
    text = out.stdout
    raw = {}
    for line in text.splitlines():
        c = A.cells(line)
        if len(c) == 9 and c[0].isdigit():
            raw[c[0]] = line
    return A.completion(A.rows_of(text), raw)


def test_the_completion_sentence_names_the_head_it_was_computed_at():
    """The sha in that sentence is generated, and it has to be true.

    A NUMBER THAT NAMES THE WRONG HEAD IS THE SAME DEFECT AS A NUMBER THAT
    MEASURES THE WRONG THING, just quieter: the line said "at 973f876a" while
    main had moved on, and the figures were still right, so nothing failed and
    nothing pointed at it. The line is written by scripts/score_audit.py
    --completion now, and this test recomputes the figures at the commit it
    names and refuses the line when the table has moved since.
    """
    doc = _doc()
    m = re.search(r"completion count at `([0-9a-f]{7,40})`", doc)
    assert m, "the completion sentence does not name the head it was computed at"
    at = m.group(1)
    here = A.completion(A.rows_of(doc), {c[0]: ln for ln in doc.splitlines()
                                         for c in [A.cells(ln)]
                                         if len(c) == 9 and c[0].isdigit()})
    there = _completion_at(at)
    assert there == here, (
        f"the sentence names {at}, but the table at {at} counts "
        f"{there} while this tree counts {here}: regenerate it with "
        f"scripts/score_audit.py --completion")
    # and the head it names has to be a commit this tree still contains
    anc = _git("merge-base", "--is-ancestor", at, "HEAD")
    assert anc.returncode == 0, (
        f"{at} is not an ancestor of HEAD"
        + (" (this clone is shallow, so its ancestry is cut)" if _shallow()
           else ""))


def test_the_config_field_count_is_the_dataclass():
    """Row 104's field count is the dataclass's, not a number that drifts.

    The cell said 168 fields with 165 defaulted while the Config dataclass had
    174 and 171: two settings were added (#94) and the sentence went stale the
    way every hand-typed count in this document has (20 Dec). The count is
    checked here instead of trusted, and the three that are not defaulted are
    the ones a run cannot invent - so a change to that number is a change
    somebody has to mean.
    """
    import dataclasses
    from stick.config import Config

    fields = dataclasses.fields(Config)
    defaulted = [f for f in fields
                 if f.default is not dataclasses.MISSING
                 or f.default_factory is not dataclasses.MISSING]
    doc = open(DOC, encoding="utf-8").read()
    row = [ln for ln in doc.splitlines() if ln.startswith("| 104 |")]
    assert row, "row 104 is missing from the document"
    m = re.search(r"(\d+) fields, (\d+) of them defaulted", row[0])
    assert m, "row 104 no longer states its field count"
    assert (int(m.group(1)), int(m.group(2))) == (len(fields), len(defaulted)), (
        "the document says {} fields and {} defaulted; the dataclass has {} "
        "and {}".format(m.group(1), m.group(2), len(fields), len(defaulted)))
