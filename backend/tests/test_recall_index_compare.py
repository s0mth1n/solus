"""The comparison harness (row 22, main 12-18).

The index is additive: recall keeps its own path, and the index sits beside it
until something can show it does not lose what recall does today. This is that
something. For each query, run BOTH paths over the same store and require:

  * every fact recall returns today is still returned by the index, and
  * no old hit ranks worse than another old hit - their order is preserved.

"Present" is by normalised text, because the index may carry the same fact from
a different source and that is a win, not a miss. "Not worse" is about the
order among the old hits, which is the only comparison between two result lists
that means anything: absolute positions differ because the index also returns
task notes, reminders and people that recall cannot see at all.
"""
import re
import time

import pytest

from stick import index
from stick.store import Store
from test_core import make_cfg

QUERIES = [
    "where is my dentist",
    "Suresh Kalyani Nagar",
    "when is my flight to Delhi",
    "what did I say about the passport",
    "who is Ravi",
    "dentist",
]


@pytest.fixture()
def store(tmp_path):
    cfg = make_cfg(tmp_path, [])
    st = Store(cfg.data_dir)
    now = time.time()
    st.remember("fact", "Suresh is my dentist and he is in Kalyani Nagar",
                source="chat", trust="owner")
    st.remember("fact", "my flight to Delhi is on the 18th at 6am",
                source="chat", trust="owner")
    st.remember("fact", "Ravi is my landlord and he fixes the water pump",
                source="chat", trust="owner")
    st.remember("fact", "the passport renewal needs two photographs",
                source="chat", trust="owner")
    st.remember("preference", "I prefer the morning slot for appointments",
                source="chat", trust="owner")
    st.add_message("chat", "user", "can you look at the dentist options")
    st.add_message("chat", "assistant", "Suresh is the one in Kalyani Nagar")
    st.task_create("flight options", "compare Delhi fares for the 18th",
                   origin_msg=1)
    st.todo_add("renew the passport before the trip")
    st.db.execute("INSERT INTO projects(name, created) VALUES (?,?)",
                  ("stick", now))
    st.reminder_add(now + 3600, "call Suresh about the tooth")
    st.db.execute(
        "INSERT INTO people(name, relation, notes, created, updated) VALUES "
        "(?,?,?,?,?)", ("Ravi", "landlord", "fixes the water pump", now, now))
    st.db.commit()
    index.rebuild(st)          # the fixture name is `store`; the store is st
    yield st
    st.close()


def _norm(s: str) -> str:
    return index._norm_text(s)


def _shares_a_word(line: str, query: str) -> bool:
    words = {w for w in re.findall(r"\w+", query.lower()) if len(w) > 2}
    return bool(words & set(re.findall(r"\w+", line.lower())))


def compare(store, query):
    """(old lines that actually match, all new hits, missing, order kept, the
    old lines that were recall's padding).

    RECALL PADS (measured here, main 12-18): beside its matches, and when it
    has none, recall returns the newest fact anyway - "dentist" came back with
    "Ravi is my landlord and he fixes the water pump", which shares no word
    with it. That is the reply layer's "did you mean" behaviour, not a match,
    and an index must not invent it. So the comparison is against the lines
    that match; the padded ones are counted and reported."""
    old = [str(x) for x in store.recall(query)]
    matched = [ln for ln in old if _shares_a_word(ln, query)]
    padded = [ln for ln in old if ln not in matched]
    new = index.search_all(store, query, k=20)
    new_texts = [_norm(h["text"]) for h in new]
    missing, positions = [], []
    for line in matched:
        key = _norm(line)
        hit = next((i for i, t in enumerate(new_texts)
                    if key in t or t in key), None)
        if hit is None:
            missing.append(line)
        else:
            positions.append(hit)
    return matched, new, missing, positions == sorted(positions), padded


@pytest.mark.parametrize("query", QUERIES)
def test_the_index_loses_nothing_recall_answers_today(store, query):
    old, new, missing, order_ok, padded = compare(store, query)
    # EVERY QUERY IN THIS LIST IS GATED (main 12-18): the ones recall cannot
    # answer at all are not in it - a skip that says "nothing to compare" is
    # not a test. They are asserted on the index's side below, where the claim
    # they actually make lives.
    assert old, (query, "recall answered nothing, so this query belongs in "
                        "test_the_queries_recall_cannot_answer instead")
    assert not missing, (query, missing, [h["text"] for h in new])
    assert order_ok, (query, old, [h["text"] for h in new])


def test_the_queries_recall_cannot_answer(store):
    """THE TWO THAT WERE UNGATED ARE ASSERTIONS NOW (main 12-18). recall reads
    memory rows only, so a project and a reminder can never have an old
    answer: they live in tables recall does not read. That is the claim, so it
    is asserted rather than skipped - recall returns nothing, the index returns
    the row, and it comes from the table the question is about."""
    for query, source in (("the stick project", "projects"),
                          ("what am I reminding about", "reminders")):
        old, new, missing, order_ok, padded = compare(store, query)
        assert old == [], (query, old)
        assert new, (query, "the index returned nothing either")
        assert any(h["source"] == source for h in new), (
            query, source, [h["source"] for h in new])


def test_the_index_reaches_things_recall_cannot_see(store):
    """The point of the row: a fact that lives in a reminder or a person's
    record is not reachable by the old path at all."""
    new = index.search_all(store, "water pump")
    assert any("water pump" in _norm(h["text"]) for h in new), new
    old, _new, missing, order_ok, _padded = compare(store, "water pump")
    assert not missing, (old, [h["text"] for h in new])
    assert order_ok
