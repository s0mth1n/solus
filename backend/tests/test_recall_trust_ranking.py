"""Source trust decides the answer when the match and the age do not.

Trust is 0.2 of the recall score (_rank_recall: 0.5 relevance + 0.3 recency x
relevance + 0.2 trust). Until this file nothing failed if it stopped being
used: flattening _TRUST_WEIGHT to 1.0 left every recall test in the tree green,
test_recall_corpus included. That was measured, not assumed (main 12-17), and
this is the test that closes it.

Each case below is built so trust is the only thing that can decide it: two
facts that match the question with the same words and the same length, stored
at the same moment, one he told me and one that came off a page. The untrusted
row is written LAST, so a ranker that ignores trust puts it on top through the
id tie-break (equal bm25 comes back ORDER BY id DESC, newest first) and the
test fails rather than passing on insertion order. That direction was measured:
written first, the untrusted row stayed second under a flattened trust weight
and the test passed when it should not have.

THE TWO FACTS ARE NOT TWO VALUES FOR ONE THING, on purpose. "the wifi password
is hunter3" against "the wifi password is hunter2" looks like a correction, and
recall's conflict pass takes it over and serves one line with the other marked
as replaced - a different rule, pinned by test_recall_conflict. Trust decides
between facts that both stand, so the case here is a pair that both stand:
where the router is, said once by a page and once by him.
"""

from stick.store import Store

NOW = 1_800_000_000.0


def _two_facts(st):
    """The same question answered twice, equally well, by two sources."""
    # a worker's note, confirmed but not vouched for by him: the pair has to
    # be two facts that both stand, or the tentative cap below decides it and
    # the trust WEIGHTS are never exercised
    owner = st.remember("fact", "the wifi router is on the shelf",
                        source="chat", trust="owner")
    page = st.remember("fact", "the wifi router is in the hall", source="tool",
                       trust="agent", status="confirmed")
    st.db.execute("UPDATE memory SET ts=? WHERE id IN (?,?)",
                  (NOW, page, owner))
    st.db.commit()
    return page, owner


def test_the_trusted_fact_wins_when_match_and_age_are_equal(tmp_path):
    st = Store(str(tmp_path))
    _two_facts(st)
    got = [str(x) for x in st.recall("wifi router", now=NOW)]
    assert len(got) == 2, got
    assert "on the shelf" in got[0], (
        "the fact he told me did not outrank the one off a page: " + str(got))
    assert "in the hall" in got[1], got


def test_the_gap_between_them_is_trust_and_nothing_else(tmp_path):
    """Relevance and recency are equal to the last bit; the score gap is the
    trust term, 0.2 x (1.0 - 0.6). If that stops being true the ranking rule
    has changed and this is where it should be argued about."""
    st = Store(str(tmp_path))
    page, owner = _two_facts(st)
    ex: dict = {}
    st.recall("wifi router", now=NOW, explain=ex)
    scored = {d["id"]: d for d in ex["scored"]}
    assert abs(scored[page]["rel"] - scored[owner]["rel"]) < 1e-9, scored
    assert abs(scored[page]["rec"] - scored[owner]["rec"]) < 1e-9, scored
    assert scored[owner]["tw"] == 1.0, scored[owner]
    assert scored[page]["tw"] == 0.6, scored[page]
    gap = scored[owner]["score"] - scored[page]["score"]
    assert abs(gap - 0.2 * 0.4) < 1e-9, (gap, scored)


def test_a_tentative_fact_cannot_borrow_a_high_trust_tag(tmp_path):
    """A page's fact is stored tentative, and a tentative row is capped at the
    lowest weight whatever tag it carries: a guess does not outrank what he
    said just because the writer labelled it."""
    st = Store(str(tmp_path))
    rid = st.remember("fact", "the wifi password is hunter9", source="chat",
                      trust="owner", status="tentative")
    st.db.execute("UPDATE memory SET ts=? WHERE id=?", (NOW, rid))
    st.db.commit()
    ex: dict = {}
    st.recall("wifi password", now=NOW, explain=ex)
    scored = {d["id"]: d for d in ex["scored"]}
    assert scored[rid]["tw"] == 0.3, scored[rid]


def test_a_page_fact_still_sits_below_what_he_told_me(tmp_path):
    """The other side of the cap: a web fact is stored tentative, so it lands
    at 0.3 and loses to the same words from him - which is the ranking rule
    working, not a coincidence of insertion order (the page row is last)."""
    st = Store(str(tmp_path))
    st.remember("fact", "the wifi router is on the shelf", source="chat",
                trust="owner")
    st.remember("fact", "the wifi router is in the hall", source="tool",
                trust="web")
    st.db.execute("UPDATE memory SET ts=?", (NOW,))
    st.db.commit()
    got = [str(x) for x in st.recall("wifi router", now=NOW)]
    assert len(got) == 2, got
    assert "on the shelf" in got[0], got
