"""The recall index (row 22): a projection of the store, not a second truth.

Ported shape from goto-assistant src/episodic.ts @ 7166c9d9. What these tests
hold: it rebuilds from the store's own rows, it can be thrown away, status()
says which sources are behind (including the ones rebuilt whole), the merge is
by rank position rather than by bm25 across tables, duplicates collapse to one
line, and - the deliverable - the queries recall answers today are all still
answered, none ranked worse.
"""
import os
import sys
import time

import pytest

from stick import index
from stick.store import Store
from test_core import make_cfg


@pytest.fixture()
def store(tmp_path):
    cfg = make_cfg(tmp_path, [])
    st = Store(cfg.data_dir)
    yield st
    st.close()


def _seed(st):
    """One row in each of the seven sources, and a fact he would ask for."""
    st.remember("fact", "Suresh is my dentist and he is in Kalyani Nagar",
                source="chat", trust="owner")
    st.add_message("chat", "user", "my flight to Delhi is on the 18th")
    tid = st.task_create("flight options", "compare Delhi fares",
                         origin_msg=1)
    st.todo_add("renew the passport")
    st.db.execute("INSERT INTO projects(name, created) VALUES (?,?)",
                  ("stick", time.time()))
    st.reminder_add(time.time() + 3600, "call Suresh about the tooth")
    st.db.execute(
        "INSERT INTO schedules(every_seconds, next_due, text) VALUES "
        "(NULL,?,?)", (time.time() + 7200, "dentist follow up"))
    st.db.execute(
        "INSERT INTO people(name, relation, notes, created, updated) VALUES "
        "(?,?,?,?,?)", ("Suresh", "dentist", "in Kalyani Nagar",
                        time.time(), time.time()))
    st.db.commit()
    return tid


def test_the_index_is_built_from_the_stores_own_rows(store):
    _seed(store)
    done = index.rebuild(store)
    assert set(done) == set(index.RECALL_SOURCES)
    assert all(n >= 1 for n in done.values()), done
    hits = index.search_all(store, "Suresh dentist")
    assert hits
    assert any("Suresh" in h["text"] for h in hits)
    # a fact that lives in a source the old path cannot see at all
    assert {h["source"] for h in hits} & {"people", "memory", "schedule"}


def test_throwing_it_away_is_safe(store):
    _seed(store)
    index.rebuild(store)
    first = index.search_all(store, "Suresh dentist")
    for src in index.RECALL_SOURCES:
        store.db.execute(f"DELETE FROM {index._recall_table(src)}")
    store.db.execute("DELETE FROM recall_index_state")
    store.db.commit()
    assert index.search_all(store, "Suresh dentist") == []
    index.rebuild(store, incremental=False)
    again = index.search_all(store, "Suresh dentist")
    assert [h["text"] for h in again] == [h["text"] for h in first]


def test_three_incremental_rebuilds_do_not_copy_a_row_three_times(store):
    """THE BUG THE STATUS TEST WAS SATISFIED BY (gate 12-18): _recall_rows for
    the schedule source ignored its id watermark while rebuild did a plain
    INSERT, so every incremental rebuild re-inserted every reminder. The copies
    inflated `indexed`, lag came out 0, and status swore the index was current
    while a duplicated reminder outranked a genuine fact in the fusion. A
    reminder and a job are two tables with two id spaces, so they are two
    sources with a watermark each."""
    _seed(store)
    index.rebuild(store)
    before = {src: index.recall_status(store)["sources"][src]["indexed"]
              for src in index.RECALL_SOURCES}
    for _ in range(3):
        index.rebuild(store)          # incremental, nothing new
    after = {src: index.recall_status(store)["sources"][src]["indexed"]
             for src in index.RECALL_SOURCES}
    assert after == before, (before, after)
    # and the reminder is not winning the fusion by weight of copies
    hits = index.search_all(store, "Suresh tooth")
    assert hits and hits[0]["source"] == "memory", hits


def test_status_names_the_sources_that_are_behind(store):
    _seed(store)
    index.rebuild(store)
    st = index.recall_status(store)
    assert st["sources_behind"] == [], st
    # a fact written after the build: memory is rebuilt by id, so it lags
    store.remember("fact", "Ravi is my landlord", source="chat", trust="owner")
    st = index.recall_status(store)
    assert "memory" in st["sources_behind"], st
    assert st["sources"]["memory"]["mode"] == "by id"
    # people is rebuilt whole, and says so rather than pretending
    assert st["sources"]["people"]["mode"] == "whole"
    index.rebuild(store)
    assert index.recall_status(store)["sources_behind"] == []


def test_lag_comes_from_the_id_not_from_a_count(store):
    """A COUNT AGAINST A COUNT IS SATISFIED BY DUPLICATION (gate 12-18). If the
    index holds copies of a row, `indexed` is inflated, and a genuinely new row
    can hide behind them: live and indexed both move by one and the lag reads
    0. last_id against the live max cannot be hidden that way."""
    _seed(store)
    index.rebuild(store)
    tbl = index._recall_table("reminders")
    # the copy the old one-source-over-two-tables shape produced
    store.db.execute(f"INSERT INTO {tbl}(text, ref, ts, extra) "
                     f"SELECT text, ref, ts, extra FROM {tbl}")
    store.db.execute("UPDATE recall_index_state SET indexed=indexed+1 "
                     "WHERE source='reminders'")
    # and one genuinely new reminder, written after the build
    store.reminder_add(time.time() + 60, "call the plumber about the tank")
    store.db.commit()
    st = index.recall_status(store)
    assert "reminders" in st["sources_behind"], st["sources"]["reminders"]
    assert st["sources"]["reminders"]["lag"] == 1, st["sources"]["reminders"]


def test_a_reminder_that_fires_leaves_the_index(store):
    """THE DEFECT THE GATE DROVE (gate 12-18): the rows query is
    WHERE fired=0 AND id > ?, so a reminder that fires after a build produces
    no new id, nothing is re-read, and the row stayed in the index for good
    while status reported live 0, indexed 1, lag 0 and nothing behind. The
    index is a projection of what is live, so the row has to go, and status
    has to say it is current only because it is."""
    _seed(store)
    index.rebuild(store)
    assert any(h["source"] == "reminders"
               for h in index.search_all(store, "Suresh tooth")), \
        index.search_all(store, "Suresh tooth")
    store.db.execute("UPDATE reminders SET fired=1")
    store.db.commit()
    index.rebuild(store)              # incremental, and no new id arrived
    assert not [h for h in index.search_all(store, "Suresh tooth")
                if h["source"] == "reminders"], index.search_all(store,
                                                             "Suresh tooth")
    rem = index.recall_status(store)["sources"]["reminders"]
    assert (rem["live"], rem["indexed"], rem["lag"]) == (0, 0, 0), rem
    assert index.recall_status(store)["sources_behind"] == [], \
        index.recall_status(store)["sources_behind"]


def test_a_reminder_that_stops_firing_comes_back(store):
    """THE OTHER DIRECTION (gate 12-18): the leaving worked, the coming back
    did not. The insert read "id > last_id", and a returning row keeps its old
    id, which is at or below the watermark - so the delete pass could take a
    row out and nothing could put it back, and the documented incremental
    rebuild could never heal the state it had just reported. The insert reads
    the live set minus the index now, so the same sequence heals itself."""
    _seed(store)
    index.rebuild(store)
    store.db.execute("UPDATE reminders SET fired=1")
    store.db.commit()
    index.rebuild(store)
    assert not [h for h in index.search_all(store, "Suresh tooth")
                if h["source"] == "reminders"]
    # he un-fires it: the row is live again, with the id it always had
    store.db.execute("UPDATE reminders SET fired=0")
    store.db.commit()
    index.rebuild(store)
    assert [h for h in index.search_all(store, "Suresh tooth")
            if h["source"] == "reminders"], index.search_all(store, "Suresh tooth")
    rem = index.recall_status(store)["sources"]["reminders"]
    assert (rem["live"], rem["indexed"], rem["lag"]) == (1, 1, 0), rem
    assert index.recall_status(store)["sources_behind"] == []


def test_a_restored_fact_comes_back(store):
    """The same shape in a second table: a fact he un-supersedes is live
    again, and an incremental rebuild has to read it again."""
    _seed(store)
    index.rebuild(store)
    rid = store.db.execute(
        "SELECT id FROM memory WHERE text LIKE 'Suresh%'").fetchone()[0]
    store.db.execute("UPDATE memory SET superseded_by=? WHERE id=?",
                     (rid + 1000, rid))
    store.db.commit()
    index.rebuild(store)
    assert not [h for h in index.search_all(store, "dentist")
                if h["source"] == "memory"]
    store.db.execute("UPDATE memory SET superseded_by=NULL WHERE id=?", (rid,))
    store.db.commit()
    index.rebuild(store)
    assert [h for h in index.search_all(store, "dentist")
            if h["source"] == "memory"], index.search_all(store, "dentist")
    mem = index.recall_status(store)["sources"]["memory"]
    assert mem["live"] == mem["indexed"] and mem["lag"] == 0, mem


def test_the_insert_reads_the_same_live_definition_as_status(store, monkeypatch):
    """THE DRIFT THE GATE DEMONSTRATED: _RECALL_LIVE_SQL used to be a second
    copy of the condition, so editing it changed status and not the insert.
    The insert joins it now, so a live map that says a fired reminder is live
    makes the index hold it - the two cannot disagree, because there is one
    definition."""
    _seed(store)
    index.rebuild(store)
    store.db.execute("UPDATE reminders SET fired=1")
    store.db.commit()
    # the row has to be GONE before the map changes, or the test passes for
    # the wrong reason: a row the first build left in the table is not
    # evidence that the insert read the map (this is how the first version of
    # this test failed to red)
    index.rebuild(store)
    assert not [h for h in index.search_all(store, "Suresh tooth")
                if h["source"] == "reminders"]
    # the map now says a fired reminder is live (its text is what matters)
    monkeypatch.setitem(
        index._RECALL_LIVE_SQL, "reminders",
        "SELECT id FROM reminders WHERE TRIM(COALESCE(text,'')) <> ''")
    index.rebuild(store)
    rem = index.recall_status(store)["sources"]["reminders"]
    assert rem["live"] == 1, rem
    assert rem["indexed"] == 1, rem
    assert [h for h in index.search_all(store, "Suresh tooth")
            if h["source"] == "reminders"], index.search_all(store, "Suresh tooth")


def test_a_superseded_fact_leaves_the_index(store):
    """THE SAME SHAPE IN A SECOND TABLE: a state change that carries no new
    id. A fact he corrected is no longer live, and the index must not go on
    answering from it."""
    _seed(store)
    index.rebuild(store)
    assert [h for h in index.search_all(store, "dentist")
            if h["source"] == "memory"], index.search_all(store, "dentist")
    rid = store.db.execute(
        "SELECT id FROM memory WHERE text LIKE 'Suresh%'").fetchone()[0]
    store.db.execute("UPDATE memory SET superseded_by=? WHERE id=?",
                     (rid + 1000, rid))
    store.db.commit()
    index.rebuild(store)
    assert not [h for h in index.search_all(store, "dentist")
                if h["source"] == "memory"], index.search_all(store, "dentist")
    mem = index.recall_status(store)["sources"]["memory"]
    assert mem["lag"] == 0 and mem["orphaned"] == 0, mem


def test_the_same_fact_in_two_sources_is_one_line(store):
    """DEDUPE (main 12-18): a fact can live in memory and in a task note."""
    text = "renew the passport before the Delhi trip"
    store.remember("fact", text, source="chat", trust="owner")
    store.task_create("passport", text, origin_msg=1)
    store.db.commit()
    index.rebuild(store)
    hits = index.search_all(store, "passport Delhi trip")
    same = [h for h in hits if index._norm_text(h["text"]) ==
            index._norm_text(text)]
    assert len(same) == 1, hits
    # the copy he would recognise wins: his own fact, not the task
    assert same[0]["source"] == "memory", same[0]
    assert any("task" in a for a in same[0]["also"]), same[0]


def test_the_merge_is_by_rank_position_not_by_raw_bm25(store):
    """BM25 ACROSS TABLES IS NOT COMPARABLE (main 12-18). A short fact and a
    long message: whichever table has the shorter rows wins a raw-score merge.
    Fused by rank position, each source's own best hit is in the answer."""
    store.remember("fact", "Biscuit", source="chat", trust="owner")
    store.add_message("chat", "user",
                      "biscuit " * 200 + "and then a long story about a dog")
    store.db.commit()
    index.rebuild(store)
    hits = index.search_all(store, "biscuit", k=4)
    sources = {h["source"] for h in hits}
    assert {"memory", "messages"} <= sources, hits


def test_the_winner_of_a_duplicate_is_the_source_priority_not_loop_order(store):
    """_SOURCE_PRIORITY WAS ONLY IN ITS OWN DOCSTRING (gate 12-18): the winner
    was whichever source the loop reached first, which is RECALL_SOURCES
    order, so a message beat a task - the opposite of the documented
    memory > tasks > ... > messages."""
    text = "renew the passport before the trip"
    store.task_create("passport", text, origin_msg=1)
    store.add_message("chat", "user", text)
    store.db.commit()
    index.rebuild(store)
    hits = [h for h in index.search_all(store, "passport trip")
            if index._norm_text(h["text"]).endswith(
                index._norm_text(text).split()[-1])]
    same = [h for h in hits if text.split()[1] in h["text"]]
    assert same, hits
    assert same[0]["source"] == "tasks", same[0]
