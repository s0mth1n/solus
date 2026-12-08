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
