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


def _said(app):
    return " ".join(b for k, b in app.tg.sent if k == "text")


def test_promised_check_back_gets_a_real_reminder(tmp_path):
    """dogfood 12-09: "if I don't send you the visa docs tonight, check
    back tomorrow evening" got "I'll check back tomorrow evening" and no
    schedule row - a promise with nothing behind it. The promise now
    creates the reminder it names."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    app, srv = make_app(tmp_path, {"front": [
        {"content": "I'll check back tomorrow evening."}]})
    run(app.handle({"text": "if I don't send you the visa docs tonight, "
                            "check back tomorrow evening",
                    "message_id": 1}))
    srv.stop()
    assert "check back" in _said(app).lower()
    rows = app.store.reminders_upcoming(10)
    assert len(rows) == 1
    dt = datetime.fromtimestamp(rows[0]["due"], ZoneInfo(app.cfg.timezone))
    assert dt.hour == 18                       # evening, in the owner's zone
    assert rows[0]["due"] > time.time()
    assert "visa" in rows[0]["text"].lower()


def test_unbacked_check_back_promise_is_never_made(tmp_path):
    """A promise with no day in it cannot be scheduled, so it is not made:
    the promise comes out of the reply and one honest line asks for the
    time instead."""
    app, srv = make_app(tmp_path, {"front": [
        {"content": "Got it. I'll follow up on that."}]})
    run(app.handle({"text": "the visa thing is still open",
                    "message_id": 1}))
    srv.stop()
    out = _said(app)
    assert "follow up" not in out.lower()
    assert "give me a day and time" in out.lower()
    assert app.store.reminders_upcoming(10) == []


def test_a_real_reminder_behind_the_promise_keeps_the_reply(tmp_path):
    """When the turn already scheduled the reminder, the promised
    check-back stands as written."""
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    app._turn_reminder_wm = 0
    app.store.reminder_add(time.time() + 3600, "visa docs")
    out = app._back_check_back_promise(
        "I'll check back tomorrow morning.", "check back tomorrow morning")
    srv.stop()
    assert out == "I'll check back tomorrow morning."
    assert len(app.store.reminders_upcoming(10)) == 1   # no duplicate row


def _snap(app):
    app._turn_reminder_wm = app.store.db.execute(
        "SELECT COALESCE(MAX(id),0) FROM reminders").fetchone()[0]
    app._turn_reminder_snap = {
        r["id"]: (r["due"], r["fired"])
        for r in app.store.db.execute(
            "SELECT id, due, fired FROM reminders").fetchall()}
    app._turn_sched_wm = app.store.db.execute(
        "SELECT COALESCE(MAX(id),0) FROM schedules").fetchone()[0]
    app._turn_sched_snap = {
        r["id"]: (r["next_due"], r["active"])
        for r in app.store.db.execute(
            "SELECT id, next_due, active FROM schedules").fetchall()}


def test_a_made_up_reminder_move_never_reaches_the_owner(tmp_path):
    """dogfood 12-09 on fcf8756: both BC-04 live cases replied "moved to
    11am" with the DB untouched and no tool call. An unbacked claim is
    replaced with the truth."""
    app, srv = make_app(tmp_path, {"front": [
        {"content": "The 9am reminder moved to 11am."}]})
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    _now = datetime.now(ZoneInfo(app.cfg.timezone))
    nine = _now.replace(hour=20, minute=0, second=0, microsecond=0)
    if nine <= _now:
        nine += timedelta(days=1)
    nine = nine.timestamp()          # evening: "the morning one" fits nothing
    app.store.reminder_add(nine, "call the bank")
    run(app.handle({"text": "move the morning one to 11",
                    "message_id": 1}))
    srv.stop()
    out = _said(app)
    assert "moved to 11am" not in out
    assert "did not go through" in out
    assert [r["due"] for r in app.store.reminders_upcoming(10)] == [nine]


def test_a_claimed_move_is_kept_when_the_row_really_moved(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    due = time.time() + 3600
    rid = app.store.reminder_add(due, "call the bank")
    _snap(app)
    app.store.db.execute("UPDATE reminders SET due=? WHERE id=?",
                         (due + 7200, rid))
    app.store.db.commit()
    out = app._back_reminder_claim("I've moved that reminder to 11am.")
    srv.stop()
    assert out == "I've moved that reminder to 11am."


def test_a_claimed_set_is_kept_when_a_row_was_created(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    _snap(app)
    app.store.reminder_add(time.time() + 600, "call the bank")
    out = app._back_reminder_claim("Reminder set for 9am tomorrow.")
    srv.stop()
    assert out == "Reminder set for 9am tomorrow."


def test_a_plain_reply_is_never_touched_by_the_claim_guard(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    _snap(app)
    for t in ["Here is the gist of it.",
              "I've scheduled that for 7am.",      # a task, not a reminder
              "Two jobs are running."]:
        assert app._back_reminder_claim(t) == t
    srv.stop()
