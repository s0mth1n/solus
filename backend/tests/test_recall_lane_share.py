"""Relevance is the union of the two recall lanes, not a rank fusion.

COMPARISON row 18. Rank fusion was measured on 12-15 and rejected: folded
through 1/(k+rank), a near tie became a full gap and the exact answer ranked
third behind two rows that matched one word each. What was left wrong was
the other end of the same term: a semantic row took a flat 0.5, so a cosine
of 0.95 and a cosine of 0.41 scored identically and the lane's own signal was
thrown away.

Relevance is now

    rel = 1 - (1 - lex_share) * (1 - sem_share)

with each share the row's own score as a share of the best in that lane for
this query, and a lane the row is absent from contributing nothing. A
lexical-only row therefore keeps exactly its bm25 share, a row both lanes
found scores above either alone, and the value never exceeds 1, so the
0.5/0.3/0.2 weights keep their meaning. RECALL_LANE_SHARE = False restores
the old behaviour.

These are arithmetic on synthetic rows: the vector lane cannot run on this
box (_vec_ready() is False, no sqlite-vec, no embedding model), so the
cosines are handed in the way _vec_recall hands them over.
"""

import time

from solus.store import Store

NOW = 1_800_000_000.0


def _row(i, b=None, ts=None, trust="owner"):
    r = {"id": i, "text": f"fact {i}", "status": "confirmed",
         "ts": NOW if ts is None else ts, "trust": trust}
    if b is not None:
        r["b"] = b
    return r


def test_the_1215_case_is_still_first():
    """THE CASE THAT KILLED RANK FUSION (main 12-15), kept by name.

    The exact answer matched the words far better than two rows that matched
    one word each, but it was 20 days old and ranked third under pure rank
    fusion, because 1/(k+rank) makes adjacent ranks a hair apart whatever the
    bm25 gap behind them. Magnitude share fixed it and the union keeps it.
    """
    st = Store.__new__(Store)
    rows = [
        _row(1, b=-10.0, ts=NOW - 20 * 86400),   # the exact answer, both lanes
        _row(2, b=-2.0),                          # matches one word
        _row(3, b=-1.9),                          # matches one word
    ]
    out = st._rank_recall(rows, lexical_n=3, limit=3, now=NOW,
                          sims={1: 0.90})
    order = [r["id"] for r in out]
    assert order[0] == 1, order


def test_a_row_both_lanes_found_beats_one_the_same_lane_found_alone():
    """What the union buys over a plain magnitude share: two rows with the
    same bm25 share, one of which the vector lane also found, are no longer a
    tie - the second lane's signal lifts that one above the other.

    Each lane's leader takes that lane's full share and so scores 1.0 on
    relevance, which is the property of share-of-best to know: the union
    lifts the rows that are NOT leaders in either lane, and a row that leads
    a lane is already at the top of the relevance scale."""
    st = Store.__new__(Store)
    rows = [
        _row(1, b=-10.0),        # lex 1.00, the lane's leader
        _row(2, b=-6.0),         # lex 0.60, lexical only
        _row(3, b=-6.0),         # lex 0.60, and cosine 0.45 of the best
        _row(4),                 # semantic only, cosine 0.75, best cosine
    ]
    sims = {3: 0.45, 4: 0.75}
    ex = {}
    out = st._rank_recall(rows, lexical_n=3, limit=4, now=NOW, explain=ex,
                          sims=sims)
    order = [r["id"] for r in out]
    assert order.index(3) < order.index(2), order
    scored = {d["id"]: d for d in ex["scored"]}
    assert round(scored[3]["lex"], 3) == 0.6
    # the cosine share is scaled by the cosine itself (main 12-16):
    # (0.45 / 0.75) * 0.45 = 0.27
    assert round(scored[3]["sem"], 3) == 0.27
    assert round(scored[3]["rel"], 3) == 0.708      # 1 - 0.4 * 0.73
    assert round(scored[2]["rel"], 3) == 0.6        # its own lane, alone
    # a lane leader takes its share, which the scaling then holds to the
    # cosine it actually scored
    assert scored[1]["rel"] == 1.0
    assert scored[4]["rel"] == 0.75
    # the switch off makes 3 and 2 a tie on relevance, and the tie keeps the
    # incoming order, so the single-lane row leads
    st.RECALL_LANE_SHARE = False
    out_off = st._rank_recall(rows, lexical_n=3, limit=4, now=NOW, sims=sims)
    order_off = [r["id"] for r in out_off]
    assert order_off.index(2) < order_off.index(3), order_off


def test_a_semantic_only_row_takes_its_cosine_share():
    """The defect the flat 0.5 was: a strong semantic hit lost to a weak
    lexical one, because every semantic row scored the same 0.5 whatever its
    cosine. A share of the best needs a leader in the lane to measure
    against, so the candidate set here has the strongest lexical row in it
    and the weak one the semantic hit has to beat."""
    st = Store.__new__(Store)
    rows = [
        _row(1, b=-10.0),       # lex 1.00, the lane's leader
        _row(2, b=-7.0),        # lex 0.70, the weak lexical row
        _row(3),                # semantic only, cosine 0.90, best cosine
    ]
    sims = {3: 0.90}
    out = st._rank_recall(rows, lexical_n=2, limit=3, now=NOW, sims=sims)
    order = [r["id"] for r in out]
    assert order.index(3) < order.index(2), order
    # and the flat value it replaces would have put it below the weak row
    st.RECALL_LANE_SHARE = False
    out_off = st._rank_recall(rows, lexical_n=2, limit=3, now=NOW, sims=sims)
    order_off = [r["id"] for r in out_off]
    assert order_off.index(2) < order_off.index(3), order_off


def test_no_bm25_and_no_cosine_anywhere_keeps_the_rank_fallback():
    """With no magnitude in either lane there is no share to take, so the
    rank is all there is to use and the incoming order stands."""
    st = Store.__new__(Store)
    rows = [_row(i) for i in (4, 2, 9)]
    ex = {}
    out = st._rank_recall(rows, lexical_n=3, limit=3, now=NOW, explain=ex)
    assert [r["id"] for r in out] == [4, 2, 9]
    scored = {d["id"]: d for d in ex["scored"]}
    assert scored[4]["rel"] > scored[2]["rel"] > scored[9]["rel"]


def test_a_lone_semantic_row_is_its_own_best():
    """WHY THE SHARE IS SCALED BY THE COSINE (main 12-16).

    A share of the best alone makes a single semantic row its own best, so a
    hit at the 0.40 floor took sem_share 1.0 and tied the best lexical row on
    relevance: the flat 0.5 the union replaced, coming back through a
    different door. The cosine now multiplies its own share, so this row
    contributes what it actually scored, 0.41, and stays behind the lexical
    row that matched fully. Named for that reason, not deleted."""
    st = Store.__new__(Store)
    rows = [
        _row(1, b=-10.0),       # lex 1.00
        _row(2),                # semantic only, cosine 0.41 (the floor)
    ]
    ex = {}
    out = st._rank_recall(rows, lexical_n=1, limit=2, now=NOW, explain=ex,
                          sims={2: 0.41})
    scored = {d["id"]: d for d in ex["scored"]}
    assert round(scored[2]["sem"], 3) == 0.41
    assert round(scored[2]["rel"], 3) == 0.41
    assert scored[1]["rel"] == 1.0
    assert [r["id"] for r in out] == [1, 2], [r["id"] for r in out]


def test_a_row_in_neither_lane_gets_no_relevance():
    st = Store.__new__(Store)
    rows = [_row(1, b=-10.0), _row(2, b=-5.0), _row(3)]
    ex = {}
    st._rank_recall(rows, lexical_n=2, limit=3, now=NOW, explain=ex,
                    sims={1: 0.5})
    scored = {d["id"]: d for d in ex["scored"]}
    assert scored[3]["lex"] == 0.0 and scored[3]["sem"] == 0.0
    assert scored[3]["rel"] == 0.0
