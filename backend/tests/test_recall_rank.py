import time

from solus.store import Store


def test_recent_and_owner_facts_outrank_old_weak_ones(tmp_path):
    st = Store(str(tmp_path))
    now = time.time()
    old = st.remember("fact", "gym membership costs 1500 rupees",
                      source="tool", trust="web")
    st.db.execute("UPDATE memory SET ts=? WHERE id=?",
                  (now - 200 * 86400, old))
    new = st.remember("fact", "gym visit schedule is mon wed fri",
                      source="chat", trust="owner")
    st.db.commit()
    got = st.recall("gym", now=now)
    assert got and "schedule" in got[0]
    assert any("1500" in g for g in got)


def test_rank_keeps_lane_order_when_equal(tmp_path):
    st = Store(str(tmp_path))
    now = time.time()
    rows = [{"id": i, "text": str(i), "status": "confirmed", "ts": now,
             "trust": "owner"} for i in range(5)]
    assert [r["id"] for r in st._rank_recall(rows, 5, 3, now)] == [0, 1, 2]


def test_recall_still_returns_every_match_within_limit(tmp_path):
    st = Store(str(tmp_path))
    names = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima".split()
    for i, n in enumerate(names):
        st.remember("fact", f"the {n} widget ships from {n}town depot",
                    source="chat", trust="owner")
    got = st.recall("widget", now=time.time())
    assert len(got) == st.RECALL_LIMIT


def test_a_near_tie_on_match_quality_is_not_rescaled_into_a_full_gap():
    """Min-max scored the best candidate 1.0 and the worst 0.0 whatever the
    gap between them, so two rows whose bm25 differed by 8% of the best -
    a tie in every way that matters to a reader - were a full 0.5 of score
    apart, and the older, weaker-sourced one won on relevance alone.
    Relevance is the share of the best match, so a near tie stays a near tie
    and the recency and trust terms decide (measured 12-15 on the real
    two-row corpus behind test_recent_and_owner_facts_outrank_old_weak_ones)."""
    st = Store.__new__(Store)
    now = 1_800_000_000.0
    rows = [
        {"id": 1, "text": "gym membership costs 1500 rupees", "status": "tentative",
         "ts": now - 200 * 86400, "trust": "web", "b": -1.1854e-06},
        {"id": 2, "text": "gym visit schedule is mon wed fri", "status": "confirmed",
         "ts": now, "trust": "owner", "b": -1.0920e-06},
    ]
    out = st._rank_recall(rows, lexical_n=2, limit=2, now=now)
    assert [r["id"] for r in out] == [2, 1], [r["id"] for r in out]
