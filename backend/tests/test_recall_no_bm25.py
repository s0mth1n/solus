"""A lexical row that matched without a bm25 is not the worst match.

The lexical lane has a LIKE fallback for the queries FTS cannot answer, and
those rows carry no bm25 at all. The old ranker gave them the midpoint on
purpose - "a row with no bm25 gets the midpoint, not the worst" - because
scoring them as the worst made a real match unreachable behind anything that
had a score.

The lane-share rewrite (1.0 - (1-lex)(1-sem)) left that rule behind: with
RECALL_LANE_SHARE on, a lexical row with no magnitude falls to lex = 0.0, so
EVERY such row scores the same 0.5 floor however well it matched, and any row
with even a poor bm25 outranks it. Measured: two lexical rows, one at bm25
-2.5 and one with no bm25, scored 1.0 and 0.0 relevance; a third row with a
near-zero bm25 (0.04 of the best) beat the no-bm25 row.

The midpoint is reachable again for the lane that can produce such a row, and
only for that lane: a SEMANTIC row's lex is still 0, because its cosine is
what carries it.
"""

from solus.store import Store

NOW = 1_800_000_000.0


def _row(i, text, b=None, age=3600.0):
    d = {"id": i, "text": text, "status": "confirmed", "ts": NOW - age,
         "trust": "owner"}
    if b is not None:
        d["b"] = b
    return d


def test_a_lexical_row_with_no_bm25_sits_at_the_midpoint(tmp_path):
    st = Store(str(tmp_path))
    rows = [_row(1, "the balcony plant needs water", b=-2.5),
            _row(2, "call the bank about the loan"),
            _row(3, "the bank letter arrived", b=-0.1)]
    expl = {}
    out = st._rank_recall(rows, len(rows), 5, NOW, explain=expl)
    by_id = {d["id"]: d for d in expl["scored"]}
    assert by_id[2]["rel"] == st._MAG_MISSING_REL, by_id[2]
    assert [r["id"] for r in out] == [1, 2, 3], [r["id"] for r in out]


def test_a_semantic_row_still_takes_its_cosine_share(tmp_path):
    st = Store(str(tmp_path))
    rows = [_row(1, "the balcony plant needs water", b=-2.5),
            _row(2, "dinner was at malaka spice")]
    expl = {}
    st._rank_recall(rows, 1, 5, NOW, explain=expl, sims={2: 0.9})
    by_id = {d["id"]: d for d in expl["scored"]}
    assert by_id[2]["lex"] == 0.0, by_id[2]
    assert by_id[2]["sem"] > 0.0, by_id[2]
