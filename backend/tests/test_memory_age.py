"""A fact that quietly stopped being true.

A price he gave in June is old, not wrong. These tests pin four things: the
age is said in his own terms, a stale fact says so and names what would
refresh it, identity is never aged, and nothing in the store changes.
"""

import time

from stick import decay
from stick.store import Store, render_recall_why

NOW = 1_800_000_000.0


def _add(st, text, days, msg=None, trust="owner", source="chat"):
    i = st.remember("fact", text, source=source, trust=trust)
    st.db.execute("UPDATE memory SET ts=?, source_message_id=? WHERE id=?",
                  (NOW - days * 86400, msg, i))
    st.db.commit()
    return i


def test_a_price_is_marked_with_when_he_said_it(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the gym membership costs 1500 rupees a month", 195, msg=41)
    got = st.recall("gym membership", now=NOW)
    assert len(got) == 1
    assert "(you told me in July 2026" in got[0]
    assert "goes stale after 30 days" in got[0]
    assert "check the current price" in got[0]


def test_a_fresh_price_says_when_without_the_warning(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the gym membership costs 1500 rupees a month", 5)
    got = st.recall("gym membership", now=NOW)
    assert "(you told me in January)" in got[0]
    assert "goes stale" not in got[0]


def test_a_fact_that_does_not_decay_is_never_aged(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "my sister is called Meera", 400)
    _add(st, "i was born in Chennai", 800)
    _add(st, "my name is Tester", 900)
    # since stick/recall-source each line says where it came from; that is
    # provenance, not age, and none of these three gets an age note
    assert st.recall("sister", now=NOW) == [
        "my sister is called Meera [2025-12-11] (you told me)"]
    assert st.recall("born", now=NOW) == [
        "i was born in Chennai [2024-11-06] (you told me)"]
    assert st.recall("name", now=NOW) == [
        "my name is Tester [2024-07-29] (you told me)"]


def test_the_classification_is_stated_not_guessed(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the flight lands at 6pm", 40)
    _add(st, "the app version is 4.2", 400)
    a = st.recall("flight", now=NOW)[0]
    b = st.recall("version", now=NOW)[0]
    assert "schedule like this goes stale after 14 days" in a
    assert "confirm the time with whoever owns it" in a
    assert "version like this goes stale after 90 days" in b
    assert "check what the current version is" in b
    table = decay.table_text()
    for code in ("price", "schedule", "version", "availability", "count"):
        assert f"- {code}:" in table
    assert "never aged" in table
    assert "never deletes or retires" in table


def test_identity_wins_over_a_decaying_word(tmp_path):
    # a birthday is a date and is not a schedule
    assert decay.classify("my sister's birthday is in June") is None
    assert decay.classify("my name is Tester") is None
    assert decay.classify("i am allergic to peanuts") is None
    assert decay.classify("the gym membership costs 1500 rupees")["code"] \
        == "price"


def test_an_old_fact_is_not_offered_as_current_without_the_warning(tmp_path):
    st = Store(str(tmp_path))
    _add(st, "the rent is 22000 rupees a month", 400)
    line = st.recall("rent", now=NOW)[0]
    assert "goes stale" in line and "check the current price" in line
    assert "22000" in line                      # the fact is still offered
    why = st.recall_why("rent", now=NOW)
    assert why["picked"][0]["age"]["stale"] is True
    assert why["picked"][0]["age"]["class"] == "price"
    assert "STALE" in render_recall_why(why)


def test_ageing_changes_the_answer_not_the_store(tmp_path):
    st = Store(str(tmp_path))
    i = _add(st, "the gym membership costs 1500 rupees a month", 195)
    before = st.db.execute("SELECT id, text, ts, superseded_by, status "
                           "FROM memory WHERE id=?", (i,)).fetchone()
    st.recall("gym membership", now=NOW)
    st.recall_why("gym membership", now=NOW)
    after = st.db.execute("SELECT id, text, ts, superseded_by, status "
                          "FROM memory WHERE id=?", (i,)).fetchone()
    assert tuple(before) == tuple(after)
    assert st.db.execute("SELECT count(*) FROM memory").fetchone()[0] == 1


def test_the_tool_prints_the_classification():
    from stick import tools
    out = tools._memory_age({}, None, None)
    assert "holds 30 days" in out and "never aged" in out
    assert "memory_age" in tools.TOOLSETS["memory"]


def test_an_undated_fact_says_so_rather_than_inventing_a_date(tmp_path):
    st = Store(str(tmp_path))
    i = _add(st, "the rent is 22000 rupees a month", 400)
    st.db.execute("UPDATE memory SET ts=0 WHERE id=?", (i,))
    st.db.commit()
    got = st.recall("rent", now=NOW)
    assert got and "with no date on it" in got[0], got
