"""Why that memory came back, and what it beat.

Two things are pinned here. First, the answer does not move: the recall lines
are the exact ones the code on solus/integ produced, captured before the
explain sink existed (GOLDEN below). Second, the explanation says where the
memory came from, when, what put it above the others, and what the runner-up
lost on - and it never quotes a fact he has forgotten.
"""

import re
import time

from solus import provenance
from solus.store import Store, render_recall_why

NOW = 1_800_000_000.0

# Captured from solus/integ before this row touched store.py. Since
# solus/memory-age a decaying fact carries an age note in parentheses; the
# lines below are the same lines with that note stripped, so this still pins
# the ranking, the dates and the order exactly as they were.
GOLDEN = {
    "gym": [
        "gym visit schedule is mon wed fri [2027-01-14]",
        "the gym membership costs 1500 rupees a month [2026-06-29] (tentative)",
    ],
    "when does mom's flight land": [
        "mom's flight lands at 6pm on Friday [2027-01-13]",
    ],
    "where did we eat last week": [
        "gym visit schedule is mon wed fri [2027-01-14]",
        "mom's flight lands at 6pm on Friday [2027-01-13]",
        "the dentist is Dr Rao, appointment on the 14th [2027-01-12]",
        "dinner was at Malaka Spice, the Thai place on Lane 7 [2027-01-06]",
    ],
    "quantum flux capacitor": [],
}


def _corpus(tmp_path):
    st = Store(str(tmp_path))

    def add(text, days, trust="owner", source="chat", msg=None):
        i = st.remember("fact", text, source=source, trust=trust)
        st.db.execute("UPDATE memory SET ts=?, source_message_id=? WHERE id=?",
                      (NOW - days * 86400, msg, i))
        st.db.commit()
        return i
    add("the gym membership costs 1500 rupees a month", 200, trust="web",
        source="tool", msg=41)
    add("gym visit schedule is mon wed fri", 1, msg=88)
    add("the dentist is Dr Rao, appointment on the 14th", 3)
    add("mom's flight lands at 6pm on Friday", 2)
    add("the car service is due every 10000 km", 40)
    add("dinner was at Malaka Spice, the Thai place on Lane 7", 9)
    return st


def _without_age(line: str) -> str:
    # solus/recall-source gave every line a note saying where it came from
    # (and, for a decaying fact, the age note rides in that same bracket), so
    # the comparison strips it: what is pinned is the ranking, the dates and
    # the order, exactly as solus/integ produced them.
    return provenance.strip(line)


def test_the_answers_are_byte_identical_to_before_this_row(tmp_path):
    st = _corpus(tmp_path)
    for q, want in GOLDEN.items():
        got = [_without_age(x) for x in st.recall(q, now=NOW)]
        assert got == want, q
    priced = st.recall("gym", now=NOW)
    assert any("you told me" in x for x in priced), priced
    assert any("goes stale" in x for x in priced), priced


_OFFER = (" - offer to update it once, and take the new value if he "
          "gives one")


def _without_offer(line: str) -> str:
    return line.replace(_OFFER, "")


def test_the_explanation_is_the_answer_it_explains(tmp_path):
    st = _corpus(tmp_path)
    for q in GOLDEN:
        why = st.recall_why(q, now=NOW)
        # the refresh offer is a once-only annotation (solus/memory-refresh),
        # so two calls in a row differ by exactly that and nothing else
        assert ([_without_offer(x) for x in why["lines"]]
                == [_without_offer(x) for x in st.recall(q, now=NOW)]), q
        assert [p["line"] for p in why["picked"]] == why["lines"], q


def test_the_reason_names_his_message_and_when(tmp_path):
    st = _corpus(tmp_path)
    why = st.recall_why("gym", now=NOW)
    top = why["picked"][0]
    assert top["line"].startswith("gym visit schedule")
    assert top["from_message"] == 88
    assert top["source"] == "chat"
    assert top["when"].startswith("2027-01-14")
    # and the numbers that put it there, not just a rank
    assert top["score"] == round(0.5 * top["relevance"] + 0.3 * top["recency"]
                                 + 0.2 * top["trust"], 3)
    text = render_recall_why(why)
    # the source is said in words, not in the store's own label
    assert "message #88" in text and "you told me" in text
    assert "from chat" not in text
    assert "score 0.993 = relevance 1.0 + recency 0.977 + trust 1.0" in text


def test_the_runner_up_is_named_with_what_it_lost_on(tmp_path):
    st = _corpus(tmp_path)
    why = st.recall_why("gym", now=NOW)
    r = why["runner_up"]
    assert r is not None
    assert "gym membership" in r["line"]
    # THE TERMS THAT ACTUALLY DIFFERED (12-19). This expected
    # "recency 0.01 vs 0.98" - the 200-day-old price against the 1-day-old
    # schedule - and the ranking no longer works that way: a STANDING fact (a
    # price, a membership, something that stays true) keeps full recency by
    # design (store._standing_ids, RECALL_PIN_FULL_RECENCY), so both rows
    # carry recency ~1.0 and recency did not separate them. Measured on the
    # pair: the runner-up is rel 0.97 rec 1.00 trust 0.30, the top rel 1.00
    # rec 0.98 trust 1.00. The explanation was right and the test named a
    # dimension the pair did not lose on.
    assert "relevance 0.97 vs 1.00" in r["why_lost"]
    assert "trust 0.30 vs 1.00" in r["why_lost"]
    assert "recency" not in r["why_lost"]      # equal, so it is not claimed
    text = render_recall_why(why)
    assert "next best (also returned): the gym membership" in text
    assert ("it lost to the first on relevance 0.97 vs 1.00; "
            "trust 0.30 vs 1.00") in text


def test_a_row_that_did_not_make_the_cut_is_the_runner_up(tmp_path):
    """QUERIED WITH A WORD, NOT WITH FILLER (gate 12-18): this used to ask
    recall("the"), and it only worked because a stopword matched every row -
    the same false match that made "where did i ate" return the dentist. A
    filler word is no longer searched, so the test asks with a word that is
    really in two rows: "gym" is in the visit schedule and in the membership,
    limit 1 cuts one and the other is the runner-up."""
    st = _corpus(tmp_path)
    why = st.recall_why("gym", limit=1, now=NOW)
    assert len(why["lines"]) == 1
    r = why["runner_up"]
    assert r is not None and r["line"] != why["lines"][0]
    assert not r.get("also_returned")
    assert "runner-up: " in render_recall_why(why)


def test_an_empty_recall_says_what_it_searched_and_what_it_skipped(tmp_path):
    st = _corpus(tmp_path)
    why = st.recall_why("quantum flux capacitor", now=NOW)
    assert why["empty"] is True
    s = why["searched"]
    assert s["words"] == ["quantum", "flux", "capacitor"]
    assert s["content_match"] == 0 and s["candidates"] == 0
    b = why["not_looked_at"]
    assert b["messages_by_content"] is False
    assert b["meaning_lane"] is False
    assert "superseded" in b
    text = render_recall_why(why)
    assert "nothing came back for 'quantum flux capacitor'" in text
    assert "I looked for: quantum, flux, capacitor" in text
    assert "not looked at:" in text and "your messages by content" in text


def test_a_forgotten_fact_is_never_quoted_by_the_explanation(tmp_path):
    st = _corpus(tmp_path)
    old = st.remember("fact", "the gym is closed on Sundays",
                      source="chat", trust="owner")
    new = st.remember("fact", "the gym is open every day now",
                      source="chat", trust="owner")
    st.db.execute("UPDATE memory SET superseded_by=? WHERE id=?", (new, old))
    st.db.commit()
    # the retired row is the closest match for "sundays" and must not appear
    why = st.recall_why("sundays", now=NOW)
    blob = render_recall_why(why) + str(why)
    assert "closed on Sundays" not in blob
    assert "open every day now" not in blob or why["empty"]
    if why["empty"]:
        assert why["not_looked_at"]["superseded"] == 1
        assert "1 retired facts" in render_recall_why(why)


def test_a_remembered_but_superseded_row_still_counts_not_quotes(tmp_path):
    st = _corpus(tmp_path)
    a = st.remember("fact", "the wifi password is hunter2", source="chat")
    b = st.remember("fact", "the wifi password changed on Tuesday",
                    source="chat")
    st.db.execute("UPDATE memory SET superseded_by=? WHERE id=?", (b, a))
    st.db.commit()
    why = st.recall_why("wifi password", now=NOW)
    blob = render_recall_why(why)
    assert "hunter2" not in blob            # the retired value is not quoted
    assert why["lines"] and "changed on Tuesday" in why["lines"][0]


def test_the_tool_answers_with_the_same_explanation(tmp_path):
    from solus import tools

    class Ctx:
        store = None
    st = _corpus(tmp_path)
    Ctx.store = st
    out = tools._recall_why({"query": "gym"}, Ctx(), None)
    assert "why these came back for 'gym'" in out
    assert "message #88" in out
    assert "next best (also returned)" in out
    assert tools._recall_why({"query": ""}, Ctx(), None).startswith("error:")
