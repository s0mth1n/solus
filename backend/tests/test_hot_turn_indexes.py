"""The lookups every turn makes on turns and tasks go through an index (12-19).

`turns` gets one row per inbound message and `tasks` one per delegated job,
and nothing ever deletes either (docs/BUDGET.md has no rule for them). Every
turn asks both: turn_seen_answered (has this message id been answered?) and
turns_open read turns, and last_delivered_task, running_tasks and
open_tasks_of read tasks, several times a turn. With no index on the columns
they filter by, each was a SCAN of the whole table - a cost that grows for as
long as the box runs (turns_open 4.4 ms and turn_seen_answered 5.5 ms at
50,000 turns on this box, before the indexes; a 1-core VPS is slower).

The test runs the real store methods, takes the SQL each one sends to
SQLite, and asks SQLite for its plan, so a query rewritten later is checked
as written rather than a copy of it kept here.
"""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from stick.store import Store  # noqa: E402


def _sql_of(store, fn):
    """Every statement fn sends, with its parameters bound."""
    seen = []
    raw = store.db._raw
    raw.set_trace_callback(lambda s: seen.append(s))
    try:
        fn()
    finally:
        raw.set_trace_callback(None)
    return [s for s in seen
            if s.lstrip().upper().startswith(("SELECT", "UPDATE"))]


def _scans(store, sql):
    plan = store.db._raw.execute("EXPLAIN QUERY PLAN " + sql).fetchall()
    return [r[-1] for r in plan
            if r[-1].startswith(("SCAN turns", "SCAN tasks"))
            and "USING" not in r[-1]]


HOT = {
    "turns_open": lambda st: st.turns_open(),
    "turn_seen_answered": lambda st: st.turn_seen_answered(
        "chat", -1797000000000),
    "last_delivered_task": lambda st: st.last_delivered_task(),
    "running_tasks": lambda st: st.running_tasks(),
    "tasks_resumable": lambda st: st.tasks_resumable(),
    "open_tasks_of": lambda st: st.open_tasks_of(-1797000000000),
}


def test_every_turn_lookup_on_turns_and_tasks_uses_an_index(tmp_path):
    st = Store(str(tmp_path / "d"))
    bad = {}
    for name, fn in HOT.items():
        sqls = _sql_of(st, lambda: fn(st))
        assert sqls, name          # the method still reads the table
        for sql in sqls:
            scans = _scans(st, sql)
            if scans:
                bad[name] = (" ".join(sql.split())[:120], scans)
    assert not bad, bad


def test_a_store_made_before_the_indexes_gains_them_on_open(tmp_path):
    d = str(tmp_path / "d")
    st = Store(d)
    names = [r[0] for r in st.db.execute(
        "SELECT name FROM sqlite_master WHERE type='index'"
        " AND tbl_name IN ('turns','tasks') AND sql IS NOT NULL").fetchall()]
    assert names
    for n in names:
        st.db.execute(f"DROP INDEX {n}")
    st.db.commit()
    st.close()
    st = Store(d)
    again = {r[0] for r in st.db.execute(
        "SELECT name FROM sqlite_master WHERE type='index'"
        " AND tbl_name IN ('turns','tasks')").fetchall()}
    assert set(names) <= again
    st.close()


def test_the_answers_are_the_same_with_the_index(tmp_path):
    """An index changes how a row is found, never which: the newest answered
    turn for the id, the open stages only, the newest delivered task."""
    st = Store(str(tmp_path / "d"))
    db = st.db
    db.executemany(
        "INSERT INTO turns(msg_id, chat, text, ts, stage) VALUES (?,?,?,?,?)",
        [(-5, "chat", "a", 1.0, "interrupted"), (-5, "chat", "a", 2.0,
                                                  "answered"),
         (-5, "group:1", "b", 3.0, "running"), (-6, "chat", "c", 4.0,
                                                 "sending"),
         (-7, "chat", "d", 5.0, "running")])
    db.executemany(
        "INSERT INTO tasks(origin_msg, title, brief, status, created,"
        " finished, delivered) VALUES (?,?,?,?,?,?,?)",
        [(-5, "old", "b", "done", 1.0, 10.0, 1),
         (-5, "newer", "b", "done", 2.0, 20.0, 1),
         (-6, "undelivered", "b", "done", 3.0, 30.0, 0),
         (-7, "open", "b", "running", 4.0, None, 0)])
    db.commit()
    assert st.turn_seen_answered("chat", -5) is True
    assert st.turn_seen_answered("group:1", -5) is False
    assert [r["msg_id"] for r in st.turns_open()] == [-5, -6, -7]
    assert st.last_delivered_task()["title"] == "newer"
    assert [r["title"] for r in st.running_tasks()] == ["open"]
    assert len(st.open_tasks_of(-7)) == 1 and st.open_tasks_of(-5) == []
    # sanity: the plan check would have caught a missing index
    with sqlite3.connect(":memory:") as c:
        c.execute("CREATE TABLE turns(id INTEGER PRIMARY KEY, stage TEXT)")
        p = c.execute("EXPLAIN QUERY PLAN SELECT id FROM turns"
                      " WHERE stage='running'").fetchall()
        assert any(r[-1].startswith("SCAN turns") for r in p)
