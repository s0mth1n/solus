"""A fact he pinned stays in the answer however old it is.

COMPARISON row 18 asks for rank fusion plus a mild recency/pin boost. The
fusion (reciprocal rank over the lexical and semantic lanes) and the 30 day
half-life were already in _rank_recall; the pin was not used anywhere in
recall, so a passport number he marked as always worth showing sank below
last week's chatter purely for being old, while dream curation and forget
both already respected the pin.

The boost is mild by construction: recency is 0.3 of the score, so a pin
adds at most 0.3, against a fact that had decayed to nothing. A better
match still wins, and the knob turns it off.
"""

import time

from solus.store import Store


def _corpus(tmp_path):
    """One old fact worth pinning, one recent fact sharing its word."""
    st = Store(str(tmp_path))
    now = time.time()
    old = st.remember("fact", "passport number is Z1234567", source="chat",
                      trust="owner")
    st.db.execute("UPDATE memory SET ts=? WHERE id=?",
                  (now - 400 * 86400, old))
    st.db.commit()
    st.remember("fact", "passport office is in pune", source="chat",
                trust="owner")
    return st, old, now


def _idx(lines, needle):
    for i, line in enumerate(lines):
        if needle in line:
            return i
    return -1


def test_an_old_pinned_fact_is_not_pushed_down_by_age(tmp_path):
    st, old, now = _corpus(tmp_path)
    st.memory_pin(old, True)
    with_pin = st.recall("passport", now=now)
    st.RECALL_PIN_FULL_RECENCY = False
    without = st.recall("passport", now=now)
    assert _idx(with_pin, "Z1234567") >= 0, with_pin
    assert _idx(with_pin, "Z1234567") < _idx(without, "Z1234567"), (
        with_pin, without)
    assert _idx(with_pin, "Z1234567") == 0, with_pin


def test_an_unpinned_old_fact_still_decays(tmp_path):
    st, old, now = _corpus(tmp_path)
    ex = {}
    got = st.recall("passport", now=now, explain=ex)
    assert _idx(got, "Z1234567") > 0, got
    scored = {d["id"]: d for d in ex["scored"]}
    assert scored[old]["rec"] < 0.1, scored[old]
    assert scored[old]["pin"] is False


def test_the_pin_is_recorded_with_the_score(tmp_path):
    st, old, now = _corpus(tmp_path)
    st.memory_pin(old, True)
    ex = {}
    st.recall("passport", now=now, explain=ex)
    scored = {d["id"]: d for d in ex["scored"]}
    assert scored[old]["pin"] is True
    assert scored[old]["rec"] == 1.0
    others = [d for d in ex["scored"] if d["id"] != old]
    assert others and all(d["pin"] is False for d in others), others


def test_a_pin_adds_nothing_above_a_fresh_row():
    # a pin is an exemption from age, not a bonus: an aged pinned row and a
    # fresh row that matched equally and share trust score the SAME, so a
    # pin can never outrank a better or equal fresh match
    st = Store.__new__(Store)
    now = 1_800_000_000.0
    rows = [
        {"id": 1, "text": "old pinned", "status": "confirmed",
         "ts": now - 400 * 86400, "trust": "owner", "b": -10.0},
        {"id": 2, "text": "fresh", "status": "confirmed",
         "ts": now, "trust": "owner", "b": -10.0},
    ]
    ex = {}
    st._rank_recall(rows, lexical_n=2, limit=2, now=now, explain=ex,
                    pinned={1})
    scored = {d["id"]: d for d in ex["scored"]}
    assert scored[1]["score"] == scored[2]["score"], scored


def test_a_stronger_match_beats_a_pinned_weaker_one():
    st = Store.__new__(Store)
    now = 1_800_000_000.0
    rows = [
        {"id": 1, "text": "old pinned, 10% weaker match", "status": "confirmed",
         "ts": now - 400 * 86400, "trust": "owner", "b": -9.0},
        {"id": 2, "text": "fresh, best match", "status": "confirmed",
         "ts": now, "trust": "owner", "b": -10.0},
    ]
    out = st._rank_recall(rows, lexical_n=2, limit=2, now=now, pinned={1})
    assert [r["id"] for r in out] == [2, 1], [r["id"] for r in out]


def test_a_better_match_still_beats_a_pin(tmp_path):
    # arithmetic on rows with a stated bm25: a weak old pinned row must not
    # overtake a strong recent one, or the pin would be a trump card
    st = Store.__new__(Store)
    now = 1_800_000_000.0
    rows = [
        {"id": 1, "text": "weak old pinned", "status": "confirmed",
         "ts": now - 400 * 86400, "trust": "owner", "b": -1.0},
        {"id": 2, "text": "strong recent", "status": "confirmed",
         "ts": now, "trust": "owner", "b": -10.0},
    ]
    out = st._rank_recall(rows, lexical_n=2, limit=2, now=now, pinned={1})
    assert [r["id"] for r in out] == [2, 1], [r["id"] for r in out]


def test_the_knob_turns_the_boost_off(tmp_path):
    st, old, now = _corpus(tmp_path)
    st.memory_pin(old, True)
    st.RECALL_PIN_FULL_RECENCY = False
    ex = {}
    got = st.recall("passport", now=now, explain=ex)
    scored = {d["id"]: d for d in ex["scored"]}
    assert scored[old]["pin"] is False
    assert scored[old]["rec"] < 0.1
    assert _idx(got, "Z1234567") > 0, got


def test_a_hand_built_store_has_no_pins():
    # the arithmetic tests build rows without a database: the pin lookup
    # must not raise there
    st = Store.__new__(Store)
    assert st._pinned_ids([{"id": 1}, {"id": 2}]) == set()


def test_equal_scores_come_back_in_the_order_the_lanes_delivered():
    """A tie must break by lane order, not by iteration order: same rows,
    same answer, every run. Two runs are compared because a ranker whose
    ties fell out of dict or set order returns different orders for the
    same input and looks like a ranking bug."""
    st = Store.__new__(Store)
    now = 1_800_000_000.0
    rows = [{"id": i, "text": str(i), "status": "confirmed", "ts": now,
             "trust": "owner", "b": -10.0} for i in (7, 3, 9, 1)]
    first = [r["id"] for r in st._rank_recall(rows, 4, 4, now)]
    second = [r["id"] for r in st._rank_recall(rows, 4, 4, now)]
    assert first == second == [7, 3, 9, 1], (first, second)
