"""A fact op that did not apply is named, not swallowed (#45, 12-19).

THE DEFECT, measured on main 72e472dc. `dream.apply_proposal` verifies every
op against the owner message it quotes, and a failed op was `continue`d before
any counter moved:

    for a in prop["add"]:
        if not isinstance(a, dict) or not _quote_ok(...):
            continue
        if store.remember(...):
            added += 1

So a nightly proposal with two adds - one quoting words that are in the source,
one quoting words nobody said - applied the first, threw the second away, and
answered {"added": 1, "dropped": 0}. The fabricated fact not landing is the
right half; a pass that quietly half-applied looking clean is the wrong one.

THE FIX. `lost` counts the ops that did not apply and `lost_ops` names each one
with the reason, while `dropped` keeps its existing meaning: the rows this pass
retired. A row retired and an op thrown away are different events, and one
field cannot hold both.

WHAT IS NOT A LOST OP: a fact the store already holds. The store answers a
duplicate with None, meaning the fact is in memory and was not dropped, so it
is not counted as lost - only an op that left no trace in the store is.
"""
import json

from solus import dream as dr
from solus.store import Store


def _seeded(tmp_path):
    """One owner message, and the id the ops will quote."""
    st = Store(str(tmp_path))
    st.add_message("chat", "user",
                   "mom's flight lands at 6pm on sunday, my sister is called "
                   "Meera")
    mid = st.db.execute("SELECT MAX(id) FROM messages").fetchone()[0]
    return st, mid


def test_one_good_add_and_one_fabricated_add_names_the_lost_one(tmp_path):
    """The reproduction from the issue."""
    st, mid = _seeded(tmp_path)
    try:
        got = dr.apply_proposal(st, {"add": [
            {"kind": "fact", "text": "mom's flight lands at 6pm on sunday",
             "src": mid, "quote": "mom's flight lands at 6pm on sunday"},
            {"kind": "fact", "text": "my sister is called Meera",
             "src": mid, "quote": "my brother is called Ravi"},
        ]})
        rows = [r["text"] for r in
                st.db.execute("SELECT text FROM memory")]
    finally:
        st.close()
    assert got["added"] == 1, got
    assert got["dropped"] == 0, got          # nothing was retired: not this
    assert got["lost"] == 1, got
    lost = got["lost_ops"][0]
    assert lost["op"] == "add", lost
    assert lost["text"] == "my sister is called Meera", lost
    assert "quote" in lost["why"], lost
    assert not any("Meera" in t for t in rows), rows


def test_a_drop_of_a_row_it_cannot_drop_is_named(tmp_path):
    """A drop the store refuses is an op that did not apply, and the report
    says which row and why."""
    st, mid = _seeded(tmp_path)
    try:
        rid = st.remember("fact", "the plumber comes thursday",
                          status="confirmed", trust="owner")
        got = dr.apply_proposal(st, {"drop": [
            {"id": rid, "src": mid, "quote": "my sister is called Meera"}]})
        row = st.db.execute("SELECT status, superseded_by FROM memory "
                            "WHERE id=?", (rid,)).fetchone()
    finally:
        st.close()
    assert got["dropped"] == 0, got
    assert got["lost"] == 1, got
    lost = got["lost_ops"][0]
    assert lost["op"] == "drop" and lost["id"] == rid, lost
    assert "not a tentative row" in lost["why"], lost
    assert row["status"] == "confirmed" and not row["superseded_by"], dict(row)


def test_a_clean_pass_reports_nothing_lost(tmp_path):
    """The guard: a pass whose ops all applied is still a clean pass."""
    st, mid = _seeded(tmp_path)
    try:
        got = dr.apply_proposal(st, {"add": [
            {"kind": "fact", "text": "mom's flight lands at 6pm on sunday",
             "src": mid, "quote": "mom's flight lands at 6pm on sunday"}]})
    finally:
        st.close()
    assert got["added"] == 1, got
    assert got["lost"] == 0 and got["lost_ops"] == [], got


def test_a_fact_already_held_is_not_a_lost_op(tmp_path):
    """The store answering "a live row already says this" is the fact being
    kept, not the op being thrown away."""
    st, mid = _seeded(tmp_path)
    try:
        st.remember("fact", "mom's flight lands at 6pm on sunday",
                    status="confirmed", trust="owner")
        got = dr.apply_proposal(st, {"add": [
            {"kind": "fact", "text": "mom's flight lands at 6pm on sunday",
             "src": mid, "quote": "mom's flight lands at 6pm on sunday"}]})
    finally:
        st.close()
    assert got["added"] == 0, got
    assert got["lost"] == 0 and got["lost_ops"] == [], got


def test_the_nightly_pass_returns_the_lost_count(tmp_path):
    """Through the pass the owner actually runs, not only the helper."""
    st = Store(str(tmp_path))
    st.add_message("chat", "user", "mom's flight lands at 6pm on sunday")
    mid = st.db.execute("SELECT MAX(id) FROM messages").fetchone()[0]
    st.daily_note_add("talked about the flight")

    async def chat(_msgs):
        return json.dumps({"add": [
            {"kind": "fact", "text": "mom's flight lands at 6pm on sunday",
             "src": mid, "quote": "mom's flight lands at 6pm on sunday"},
            {"kind": "fact", "text": "my sister is called Meera",
             "src": mid, "quote": "my brother is called Ravi"}]})

    import asyncio
    try:
        got = asyncio.run(dr.dream(st, chat, today="2026-12-19"))
    finally:
        st.close()
    assert got["ran"] is True, got
    assert got["added"] == 1, got
    assert got["lost"] == 1, got
    assert got["lost_ops"][0]["text"] == "my sister is called Meera", got
