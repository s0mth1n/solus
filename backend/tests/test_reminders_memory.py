"""Reminders survive restarts and failed sends; memory recall and forget."""

import asyncio
import time

from solus import tools
from solus.store import Store
from test_core import make_app, run


def _capture_fail(app, fails):
    sent = []

    async def send(t, reply_to=None, buttons=None):
        if fails:
            fails.pop()
            raise RuntimeError("network down")
        sent.append(t)
        return 1
    app.tg.send = send
    return sent


def test_reminder_survives_restart_and_fires_late(tmp_path):
    st = Store(str(tmp_path))
    rid = st.reminder_add(time.time() - 3 * 3600, "call Ravi")
    st.close()
    st2 = Store(str(tmp_path))          # new process, same data dir
    due = st2.reminders_due(time.time())
    assert [r["id"] for r in due] == [rid]
    st2.close()
    app, srv = make_app(tmp_path, [])
    sent = _capture_fail(app, [])
    run(app._fire_reminder(app.store.reminders_due(time.time())[0],
                           time.time()))
    srv.stop()
    assert sent == ["Reminder: call Ravi (was due 3 h ago)"]
    assert app.store.reminders_due(time.time()) == []


def test_failed_send_keeps_reminder_and_retries_with_backoff(tmp_path):
    app, srv = make_app(tmp_path, [])
    now = time.time()
    rid = app.store.reminder_add(now - 5, "water plants")
    sent = _capture_fail(app, [1])      # first send fails
    run(app._fire_reminder(app.store.reminders_due(now)[0], now))
    assert sent == []
    # still pending, but waits out the backoff
    assert app.store.reminders_due(now + 1) == []
    due = app.store.reminders_due(now + 31)
    assert [r["id"] for r in due] == [rid]
    run(app._fire_reminder(due[0], now + 31))
    srv.stop()
    assert sent == ["Reminder: water plants"]
    assert app.store.reminders_due(now + 4000) == []


def test_backoff_caps_at_ten_minutes(tmp_path):
    st = Store(str(tmp_path))
    now = time.time()
    rid = st.reminder_add(now - 1, "x")
    for _ in range(12):
        st.reminder_failed(rid, now)
    assert st.reminders_due(now + 599) == []
    assert [r["id"] for r in st.reminders_due(now + 601)] == [rid]


def test_set_reminder_validates_minutes(tmp_path):
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    for bad in ("soon", -5, float("nan"), 10 ** 9):
        out = run(tools.run_tool("set_reminder",
                                 {"minutes": bad, "text": "t"}, ctx, app=app))
        assert out.startswith("error"), (bad, out)
    out = run(tools.run_tool("set_reminder", {"minutes": 2, "text": "t"},
                             ctx, app=app))
    srv.stop()
    assert "set for 2 min" in out
    assert len(app.store.reminders_upcoming(5)) == 1


def test_reminders_fire_in_due_order(tmp_path):
    st = Store(str(tmp_path))
    now = time.time()
    st.reminder_add(now - 10, "second")
    st.reminder_add(now - 100, "first")
    assert [r["text"] for r in st.reminders_due(now)] == ["first", "second"]


def test_old_database_gets_new_reminder_columns(tmp_path):
    import sqlite3
    db = sqlite3.connect(str(tmp_path / "solus.db"))
    db.execute("CREATE TABLE reminders (id INTEGER PRIMARY KEY AUTOINCREMENT,"
               " due REAL NOT NULL, msg_id INTEGER, text TEXT NOT NULL,"
               " fired INTEGER NOT NULL DEFAULT 0)")
    db.execute("INSERT INTO reminders(due, text) VALUES (1, 'old one')")
    db.commit()
    db.close()
    st = Store(str(tmp_path))
    assert [r["text"] for r in st.reminders_due(time.time())] == ["old one"]


def test_recall_ranks_and_survives_punctuation(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "Owner's dentist is Dr. Rao in Pune")
    st.remember("fact", "Owner likes filter coffee")
    st.remember("preference", "No basic economy flights, aisle seat")
    assert st.recall("who is my dentist?")[0].startswith("Owner's dentist")
    assert st.recall('coffee: "filter" (strong)', dated=False) == ["Owner likes filter coffee"]
    assert st.recall("a b") == []
    assert st.recall("zebra") == []


def test_forget_removes_from_index_and_recall(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "Owner lives at 12 Park Road Pune")
    st.remember("fact", "Owner likes filter coffee")
    assert st.forget("park road address") == 0
    assert st.forget("Park Road") == 1
    assert st.recall("Park Road") == []
    assert st.recall("coffee", dated=False) == ["Owner likes filter coffee"]
    st.remember("fact", "Owner lives at 9 Lake View Pune")
    assert st.recall("Lake View")
    st.close()
    st2 = Store(str(tmp_path))          # rebuild on boot keeps it consistent
    assert st2.recall("Park Road") == []
    assert st2.recall("Lake View")


def test_remember_dedup_and_tentative_flag(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "Likes tea")
    st.remember("fact", "likes tea")
    st.remember("note", "Maybe moving to Goa", status="tentative")
    assert len(st.memory_dump()) == 2
    assert st.recall("Goa", dated=False) == ["Maybe moving to Goa (tentative)"]


def test_set_reminder_coerces_none_strings(tmp_path):
    # a model that fills absent args with the string "None" means no
    # value (dogfood 12-09: set_reminder arrived with minutes="None")
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    out = run(tools.run_tool("set_reminder",
                             {"minutes": "None", "text": "t"}, ctx, app=app))
    assert out.startswith("error"), out
    out = run(tools.run_tool("set_reminder",
                             {"when": "None", "minutes": "null",
                              "text": "t"}, ctx, app=app))
    assert out.startswith("error"), out
    out = run(tools.run_tool("set_reminder",
                             {"when": "None", "minutes": 2, "text": "t"},
                             ctx, app=app))
    assert "set for 2 min" in out
    srv.stop()


def test_no_time_reminder_gets_the_default_not_a_borrowed_time(tmp_path):
    """Live m6 12-09: 'remind me to buy milk' (no time) borrowed a parked
    card's 'tomorrow evening' as 1440 minutes. No time in his words ->
    the 60-minute default, said aloud."""
    import solus.agent as ag
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    now = time.time()
    tok = ag._TURN_TEXT.set("remind me to buy milk")
    try:
        out = run(tools.run_tool("set_reminder",
                                 {"minutes": 1440, "text": "Buy milk"},
                                 ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
    r = app.store.reminders_upcoming(5)[0]
    assert abs(r["due"] - now - 3600) < 120, out
    assert "60-minute default" in out
    # a day word or a real time in his message keeps the model's value
    tok = ag._TURN_TEXT.set("remind me to buy milk tomorrow")
    try:
        run(tools.run_tool("set_reminder",
                           {"minutes": 1440, "text": "Buy milk"},
                           ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
    r = app.store.reminders_upcoming(5)[1]
    assert abs(r["due"] - now - 1440 * 60) < 120
    tok = ag._TURN_TEXT.set("remind me in 20 minutes to check the oven")
    try:
        run(tools.run_tool("set_reminder",
                           {"minutes": 20, "text": "Check the oven"},
                           ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
        srv.stop()
    r = app.store.reminders_upcoming(5)[0]
    assert abs(r["due"] - now - 1200) < 120
