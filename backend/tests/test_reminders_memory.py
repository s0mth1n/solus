"""Reminders survive restarts and failed sends; memory recall and forget."""

import asyncio
import contextlib
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from solus import tools
from solus.store import Store
from test_core import make_app, run

@contextlib.contextmanager
def _process_zone(name):
    """Run the process in a zone that is NOT his, so a line formatted from the
    box's clock fails here instead of on someone else's CI.

    Same helper as tests/test_day_timezone.py: hold the environment still, then
    assert. This one holds the ZONE still rather than the instant, because the
    defect these two tests had was a zone, not a moment.
    """
    import os
    old = os.environ.get("TZ")
    os.environ["TZ"] = name
    time.tzset()
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()


def _his_hm(app, ts: float) -> str:
    """The time HE would read for `ts`: his configured zone, not the box's.

    Computed from cfg.timezone rather than through app._clock_hm, so that a
    product that went back to the box's clock moves one side of the assertion
    only. The dedicated guard is test_the_reminder_line_uses_his_zone_not_the_
    box_clock; this helper keeps these two exact-sentence assertions honest
    from any box.
    """
    return datetime.fromtimestamp(ts, ZoneInfo(app.cfg.timezone)) \
        .strftime("%H:%M")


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
    # fired with the process in a zone that is NOT his: a product that went
    # back to the box's clock reds here on any box, not only on the UTC one
    with _process_zone("UTC"):
        run(app._fire_reminder(app.store.reminders_due(time.time())[0],
                               time.time()))
    srv.stop()
    # the exact sentence, not a substring: one parenthetical carrying the
    # scheduled time and how late it is - and the time is HIS, from
    # cfg.timezone rather than from the product's own formatter, so a change
    # to _clock_hm moves one side of this assertion only
    _due = _his_hm(app, app.store.db.execute(
        "SELECT due FROM reminders WHERE id=?", (rid,)).fetchone()["due"])
    assert sent == [f"Reminder: call Ravi (due {_due}, 3 h ago)"]
    assert app.store.reminders_due(time.time()) == []


def test_failed_send_keeps_reminder_and_retries_with_backoff(tmp_path):
    app, srv = make_app(tmp_path, [])
    now = time.time()
    rid = app.store.reminder_add(now - 5, "water plants")
    sent = _capture_fail(app, [1])      # first send fails
    # the retry's line is held to the same zone: on a box that happens to be
    # in his zone, a product that read the box's clock would be invisible
    with _process_zone("UTC"):
        run(app._fire_reminder(app.store.reminders_due(now)[0], now))
        assert sent == []
        # still pending, but waits out the backoff
        assert app.store.reminders_due(now + 1) == []
        due = app.store.reminders_due(now + 31)
        assert [r["id"] for r in due] == [rid]
        run(app._fire_reminder(due[0], now + 31))
    srv.stop()
    _due2 = _his_hm(app, app.store.db.execute(
        "SELECT due FROM reminders WHERE id=?", (rid,)).fetchone()["due"])
    assert sent == [f"Reminder: water plants (set for {_due2})"]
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
    # the dentist fact is ranked first, and it may arrive joined to the
    # other fact about him ("Owner: ...; likes filter coffee",
    # solus/recall-combine), so the assertion is about the fact, not the
    # prefix
    assert "Owner's dentist is Dr. Rao" in st.recall("who is my dentist?")[0]
    # since solus/recall-source a line says where it came from, and since
    # solus/recall-combine two facts about one person arrive joined; this
    # row was written straight into the store, so it has no source to name
    got = st.recall('coffee: "filter" (strong)', dated=False)
    assert len(got) == 1 and "likes filter coffee" in got[0], got
    # a joined line now ends by saying how many facts it holds
    # (solus/recall-merge-count), so the note is pinned where it sits
    assert "(I am not sure where I got it)" in got[0], got
    assert st.recall("a b") == []
    assert st.recall("zebra") == []


def test_forget_removes_from_index_and_recall(tmp_path):
    st = Store(str(tmp_path))
    st.remember("fact", "Owner lives at 12 Park Road Pune")
    st.remember("fact", "Owner likes filter coffee")
    assert st.forget("park road address") == 0
    assert st.forget("Park Road") == 1
    assert st.recall("Park Road") == []
    # a line says where it came from now (solus/recall-source), and a row
    # written straight into the store has no source to name
    got = st.recall("coffee", dated=False)
    assert len(got) == 1 and got[0].startswith("Owner likes filter coffee"), got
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
    got = st.recall("Goa", dated=False)
    assert len(got) == 1 and got[0].startswith("Maybe moving to Goa (tentative)"), got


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


def test_a_reminder_that_lands_clears_an_earlier_failure_note(tmp_path):
    """REG-609 (main 12-11): the turn that set a reminder also sent "One
    thing did not go through: could not read the time". A note about what
    did not go through belongs to the step that failed; when a later step
    in the same turn lands, the note is stale. Only schedule_gated used to
    clear it, so success on a sibling path left it set."""
    import json as _json
    app, srv = make_app(tmp_path, [])
    app._front_ctx = tools.ToolContext(app.cfg, app.store)
    app._approved_tool_failure = "could not read the time"
    out = run(app._front_tool_inner({"function": {
        "name": "set_reminder",
        "arguments": _json.dumps({"minutes": 2, "text": "call the plumber"})}}))
    srv.stop()
    assert "set for 2 min" in out, out
    assert getattr(app, "_approved_tool_failure", None) is None


def test_a_day_with_no_time_asks_and_never_picks_a_boundary(tmp_path):
    """REG-610 (owner ruling 12-11): "remind me on friday to call the
    plumber" - a day and no time - was set for 2:30 AM, the next hour
    boundary, and he was told it was set. A day with no time asks for the
    time in one short line; it never invents one and never says it is
    set."""
    import solus.agent as ag
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    tok = ag._TURN_TEXT.set("remind me on friday to call the plumber")
    try:
        out = run(tools.run_tool(
            "set_reminder", {"minutes": 1440, "text": "Call the plumber"},
            ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
    srv.stop()
    assert app.store.reminders_upcoming(5) == [], out
    assert out.startswith("error") and "what time" in out, out
    assert "never say it is set" in out, out


def test_a_time_he_never_gave_cannot_be_scheduled_whatever_shape_it_arrives(
        tmp_path):
    """The live fault's exact shape: the model hands back a boundary time
    ("friday 2:30am") for a day he named with no hour. A time he did not
    give is not schedulable, whatever shape it arrives in."""
    import solus.agent as ag
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    tok = ag._TURN_TEXT.set("remind me on friday to call the plumber")
    try:
        out = run(tools.run_tool(
            "set_reminder", {"when": "friday 2:30am",
                             "text": "Call the plumber"}, ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
    srv.stop()
    assert out.startswith("error") and "what time" in out, out
    assert app.store.db.execute(
        "SELECT count(*) AS c FROM schedules").fetchone()["c"] == 0, out


def test_a_part_of_day_uses_a_sensible_hour_and_says_which(tmp_path):
    """Owner ruling 12-11: "friday morning" uses a sensible hour, states
    which hour it picked, and lets him correct it."""
    import solus.agent as ag
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    tok = ag._TURN_TEXT.set("remind me friday morning to call the plumber")
    try:
        out = run(tools.run_tool(
            "set_reminder", {"text": "Call the plumber"}, ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
    srv.stop()
    assert out.startswith("scheduled"), out
    assert "09:00" in out, out
    # the hour was ours, not his: the reply is told to name it
    assert "if you picked one" in out or "name it" in out, out
    rows = app.store.db.execute(
        "SELECT text, next_due FROM schedules").fetchall()
    assert rows, out
    from datetime import datetime
    from zoneinfo import ZoneInfo
    due = datetime.fromtimestamp(rows[0]["next_due"], ZoneInfo("Asia/Calcutta"))
    assert (due.hour, due.minute) == (9, 0), due


def test_no_time_reminder_gets_no_row_and_not_a_borrowed_time(tmp_path):
    """REVERSED ON PURPOSE (owner ruling 12-17). Live m6 12-09: "remind me to
    buy milk" (no time) borrowed a parked card's "tomorrow evening" as 1440
    minutes, and the fix then was the 60-minute default. The ruling now is
    that the default is the same fault in the other direction - a time nobody
    chose - so the tool writes nothing for an untimed ask and asks. What the
    old assertion protected against (a borrowed time) is still protected: no
    row at all."""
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
    assert out.startswith("error"), out
    assert "no time" in out.lower(), out
    assert app.store.reminders_upcoming(5) == [], [
        dict(r) for r in app.store.reminders_upcoming(5)]
    # a day word with no hour is a question, not the model's value: the
    # old pin here asserted the opposite (1440 minutes from the model) and
    # the owner ruled it wrong on 12-11 - "remind me tomorrow" asks what
    # time (REG-610)
    tok = ag._TURN_TEXT.set("remind me to buy milk tomorrow")
    try:
        out2 = run(tools.run_tool("set_reminder",
                                  {"minutes": 1440, "text": "Buy milk"},
                                  ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
    assert out2.startswith("error") and "what time" in out2, out2
    # and it wrote nothing either: "remind me tomorrow" with no hour is a
    # question (REG-610), and since 12-17 a question is all it is
    assert app.store.reminders_upcoming(5) == [], [
        dict(r) for r in app.store.reminders_upcoming(5)]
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
    # two steps: the light-turn backstop (agent.py:23342) re-runs a light
    # answer that claims an action, so the claim has to be there for both
    # calls - one step leaves the re-run the mock's default "?"
    app, srv = make_app(tmp_path, {"front": [
        {"content": "The 9am reminder moved to 11am."},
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
    # the store, not the correction sentence: that sentence moves (gate 2)
    assert [r["due"] for r in app.store.reminders_upcoming(10)] == [nine]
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


def test_no_time_reminder_writes_no_row_and_asks_when(tmp_path):
    """REVERSED ON PURPOSE (owner ruling 12-17). This used to assert the
    opposite - live 12-10 (441e47e): "remind me to buy milk" came back as a
    question with no row, and the fix then was to force the sixty-minute
    default whatever the model did. The ruling now is that the default is the
    same fault in the other direction: a reminder at a time nobody chose fires
    too early or misses, and asking is one turn. What the default protected
    against - the model inventing a cadence - is handled now by the request
    shape and the cadence guard, so the row must not exist.

    The old assertion is not loosened here; it is the opposite assertion, and
    it is the owner's call that changed."""
    app, srv = make_app(tmp_path, [
        {"content": "When should I remind you - in how many minutes?"}])
    run(app.handle({"text": "remind me to buy milk", "message_id": 1}))
    rows = app.store.reminders_upcoming(5)
    assert rows == [], [dict(r) for r in rows]
    sent = [str(b) for _k, b in app.tg.sent if _k == "text"]
    assert sent and "Set for" not in sent[-1], sent
    sent = app.tg.sent[-1][1]
    # it ASKS, and it says nothing was set - the two things the old default
    # could not do (the old assertions here were the hour-out sentence)
    assert "?" in sent, sent
    assert "not set anything" in sent, sent
    assert "default" not in sent.lower(), sent
    srv.stop()


def test_a_reminder_question_sets_nothing_and_gets_answered(tmp_path):
    """THE HALF THE POSITIVE PIN COULD NOT SEE (main 12-11, verifier's pass on
    13e9832). "Remind me again what we said about Deepa and Hampi" is a
    question about the past, and the hook turned it into a 60-minute reminder
    with the fragment "again what we said about Deepa and Hampi." in it - no
    answer, a wrong row, and the row invisible until it fired. Two for two on
    the live box. A hook that writes to his reminder list must refuse to fire
    unless it can name the action."""
    cases = [
        ("remind me again what we said about Deepa and Hampi",
         "You said Deepa is in Hampi until the 14th."),
        ("remind me what the wifi password was",
         "The wifi password is on the card in the kitchen drawer."),
        ("remind me if I already sent the invoice",
         "Yes - you sent it on Tuesday morning."),
    ]
    for i, (ask, answer) in enumerate(cases):
        app, srv = make_app(tmp_path / f"q{i}", [{"content": answer}])
        run(app.handle({"text": ask, "message_id": 1}))
        rows = app.store.reminders_upcoming(5)
        assert rows == [], (ask, [dict(r) for r in rows])
        said = [str(b) for _k, b in app.tg.sent if _k == "text"]
        assert any(answer[:30] in l for l in said), (ask, said)
        assert not [l for l in said if "Set for" in l], (ask, said)
        assert not [l for l in said if "default" in l.lower()], (ask, said)
        srv.stop()


def test_a_reminder_ask_names_only_the_action_it_stores(tmp_path):
    """The stored line has to read as something he would recognise when it
    fires at 23:15 - not a fragment cut from the middle of his sentence, and
    not starting with "again"."""
    app, srv = make_app(tmp_path, [{"content": "Sure."}])
    run(app.handle({"text": "remind me again at 11:15pm to call Deepa "
                            "about the visa", "message_id": 1}))
    rows = app.store.reminders_upcoming(5)
    assert len(rows) == 1, [dict(r) for r in rows]
    assert rows[0]["text"] == "call Deepa about the visa", rows[0]["text"]
    srv.stop()


def test_the_reminder_line_uses_his_zone_not_the_box_clock(tmp_path):
    """THE ONLY TEST IN THIS FILE THAT GUARDS THE RENDERED CLOCK. Treat it
    as load-bearing, not as one of the similar tests around it. (The other
    zone-aware tests here - the stored-time ones - stayed green under the
    mutation, so they do not guard it either: this one is the guard.)

    The two tests above are red on a box in UTC and were green on one in
    IST for exactly this reason: the line is rendered in the owner's zone.
    But they now build their expectation with the same formatter the
    product uses (app._clock_hm), so a change to the formatter moves both
    sides together and they stay green - measured: making _clock_hm read
    the box clock again reds this test alone, 25 passed.

    That is the right shape for an exact-sentence assertion, since it
    measures the sentence rather than the zone. It also means those two no
    longer guard the clock at all: if this test is ever removed or folded
    into them, nothing does. Keep it, and keep the zone it uses one that
    neither box is likely to be in."""
    from zoneinfo import ZoneInfo

    app, srv = make_app(tmp_path, [])
    app.cfg.timezone = "Pacific/Auckland"
    sent = _capture_fail(app, [])
    due = 1_800_000_000.0                     # a fixed instant
    rid = app.store.reminder_add(due, "call Ravi")
    try:
        run(app._fire_reminder(
            app.store.db.execute("SELECT * FROM reminders WHERE id=?",
                                 (rid,)).fetchone(), due + 10))
    finally:
        srv.stop()
    want = datetime.fromtimestamp(due, ZoneInfo("Pacific/Auckland")) \
        .strftime("%H:%M")
    box = time.strftime("%H:%M", time.localtime(due))
    assert sent and want in sent[0], (sent, want)
    if box != want:                # on a box that happens to be NZ too
        assert box not in sent[0], sent


def test_the_tool_itself_writes_no_row_for_an_untimed_ask(tmp_path):
    """THE WRITER THAT MATTERS MOST (gate 12-17). The row pin in the turn
    tests covers the reply path; the tool is what the model calls, and its own
    no-time default wrote a row an hour out for "remind me to check the box"
    even after the reply path stopped doing it. Driven directly, with his turn
    text in place, the tool must write nothing and ask for the time."""
    from solus import agent as _ag
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    tok = _ag._TURN_TEXT.set("remind me to check the box")
    try:
        out = run(tools.run_tool("set_reminder", {"text": "check the box"},
                                 ctx, app=app))
    finally:
        _ag._TURN_TEXT.reset(tok)
    srv.stop()
    assert out.startswith("error"), out
    assert "no time" in out.lower(), out
    assert app.store.reminders_upcoming(5) == [], [
        dict(r) for r in app.store.reminders_upcoming(5)]


def test_a_relative_time_said_in_words_is_a_time_he_gave(tmp_path):
    """THE PHRASINGS, NOT THE PARSER (main 12-17). The refusal guard asked
    _TIME_IN_TEXT whether his sentence contained a time, and that regex knew
    "in 60 minutes" and not "in an hour" - so "remind me in an hour to call
    the electrician" was answered with "his message gives no time. Ask him
    what time". An ordinary phrasing is a time he gave.

    A guard that decides whether a sentence contains a time has to be tested
    against the ways people say times, not against the ways the code already
    parses them.
    """
    from solus import agent as ag
    # the minutes are what the model supplies for the phrase; what is under
    # test is that the guard does not REFUSE the ask before it gets there
    for ask, obj, mins in (
            ("remind me in an hour to call the electrician",
             "call the electrician", 60),
            ("remind me in a minute to stretch", "stretch", 1),
            ("remind me in half an hour to leave", "leave", 30),
            ("remind me in one hour to call the bank", "call the bank", 60),
            ("remind me in two hours to take the pills", "take the pills",
             120),
            ("remind me in three days to renew it", "renew it", 4320),
            ("remind me in a couple of hours to check", "check", 120),
            ("remind me in an hr to move the car", "move the car", 60)):
        app, srv = make_app(tmp_path / ask.split()[-1], [])
        ctx = tools.ToolContext(app.cfg, app.store)
        tok = ag._TURN_TEXT.set(ask)
        try:
            out = run(tools.run_tool("set_reminder",
                                     {"text": obj, "minutes": mins},
                                     ctx, app=app))
        finally:
            ag._TURN_TEXT.reset(tok)
        srv.stop()
        rows = app.store.reminders_upcoming(5)
        assert not out.startswith("error"), (ask, out)
        assert rows, (ask, "no reminder was set for a time he gave in words")


def test_a_relative_offset_is_read_from_his_words_not_the_model(tmp_path):
    """THE MINUTES WRITTEN, NOT JUST THAT A ROW EXISTS (main 12-17). "in an
    hour and a half" passed the refusal guard and could still be written as
    sixty minutes, because the minutes came from the model - he asks for
    ninety, gets sixty, and the confirmation names the time. The offset is
    arithmetic in his own words, so the row is built from it."""
    from solus import agent as ag
    cases = (("remind me in an hour and a half to call the bank",
              "call the bank", 90),
             ("remind me in an hour to call the bank", "call the bank", 60),
             ("remind me in 20 minutes to check the oven", "check the oven",
              20),
             ("remind me in half an hour to leave", "leave", 30))
    for i, (ask, obj, want) in enumerate(cases):
        app, srv = make_app(tmp_path / f"r{i}", [])
        ctx = tools.ToolContext(app.cfg, app.store)
        now = time.time()
        tok = ag._TURN_TEXT.set(ask)
        try:
            # the model offers sixty for all of them: his words decide
            out = run(tools.run_tool(
                "set_reminder", {"text": obj, "minutes": 60}, ctx, app=app))
        finally:
            ag._TURN_TEXT.reset(tok)
        srv.stop()
        rows = app.store.reminders_upcoming(5)
        assert rows, (ask, out)
        assert abs(rows[0]["due"] - now - want * 60) < 120, (
            ask, want, rows[0]["due"] - now)


def test_an_offset_and_a_clock_time_that_disagree_ask_instead_of_picking(tmp_path):
    """A WRONG REMINDER IS WORSE THAN A QUESTION (main 12-17). "remind me in
    1 day at 9am" carries both: the offset reads 1440 minutes from now, the
    clock names 9am tomorrow. Picking the offset is how he asks for 9am and
    gets the hour he happened to send the message."""
    from solus import agent as ag
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    tok = ag._TURN_TEXT.set("remind me in 1 day at 9am to call the bank")
    try:
        out = run(tools.run_tool(
            "set_reminder", {"text": "call the bank", "minutes": 1440},
            ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
    srv.stop()
    assert out.startswith("error"), out
    assert "1440" in out and ("09:00" in out or "9am" in out), out
    assert app.store.reminders_upcoming(5) == [], "a row was written anyway"


def test_the_sentence_says_the_offset_the_row_keeps(tmp_path):
    """THE SENTENCE AND THE ROW FROM ONE DECISION (main 12-17). The row is
    built from his words now; nothing asserted that the line he reads says the
    same number, so a change that made the reply say "an hour" over a
    ninety-minute row would have gone unnoticed."""
    from solus import agent as ag
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    tok = ag._TURN_TEXT.set("remind me in an hour and a half to call the bank")
    try:
        out = run(tools.run_tool(
            "set_reminder", {"text": "call the bank", "minutes": 60},
            ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
    srv.stop()
    rows = app.store.reminders_upcoming(5)
    assert rows, out
    said = " ".join(str(b) for _k, b in app.tg.sent if _k == "text")
    assert "90" in said or "ninety" in said.lower(), (out, said)


def test_the_guard_reads_the_clock_the_way_the_setter_does(tmp_path):
    """THE GUARD IS NOT A SECOND OPINION (gate 3, 12-17). Two versions of the
    offset-versus-clock check decided on a phrase list, and both were wrong in
    the same direction: the first did not know word forms, so the offset won
    silently; the second read "at nine thirty" as 09:00, a time he never said.
    Gate 3 found the third: "at noon" and a bare "9:30" are clocks the
    RESOLVER reads and the list did not.

    So the guard now asks _parse_when - the function that will set the time -
    for every window of his sentence that carries a clock marker, and takes
    what it resolves. These are the cases the gate named, driven through the
    tool: each must refuse and name both readings, with no row written.
    """
    from solus import agent as ag
    for ask in ("remind me in 1 day at noon to call the bank",
                "remind me in 1 day 9:30 to call the bank",
                "remind me in 1 day at 9am to call the bank"):
        app, srv = make_app(tmp_path / ask[-14:].replace(" ", "_"), [])
        ctx = tools.ToolContext(app.cfg, app.store)
        tok = ag._TURN_TEXT.set(ask)
        try:
            out = run(tools.run_tool(
                "set_reminder", {"text": "call the bank", "minutes": 1440},
                ctx, app=app))
        finally:
            ag._TURN_TEXT.reset(tok)
        srv.stop()
        assert out.startswith("error"), (ask, out)
        assert "1440" in out, (ask, out)
        assert app.store.reminders_upcoming(5) == [], (ask, "a row was written")
    for ask, obj in (("remind me in an hour and a half to call the bank",
                      "call the bank"),
                     ("remind me in 20 minutes to check the oven",
                      "check the oven")):
        app, srv = make_app(tmp_path / obj.replace(" ", "_"), [])
        ctx = tools.ToolContext(app.cfg, app.store)
        tok = ag._TURN_TEXT.set(ask)
        try:
            out = run(tools.run_tool(
                "set_reminder", {"text": obj, "minutes": 60}, ctx, app=app))
        finally:
            ag._TURN_TEXT.reset(tok)
        srv.stop()
        assert not out.startswith("error"), (ask, out)
        assert app.store.reminders_upcoming(5), (ask, out)


def test_midnight_is_a_clock_the_resolver_reads(tmp_path):
    """THE WORD HE WOULD SAY (main 12-17). "at midnight" returned None from
    _parse_when, so a reminder he asked for at midnight could not be read as a
    time at all - and since the offset-versus-clock guard asks the resolver, it
    was blind in the same place. Midnight is now read from the table noon
    already comes from, not from a list beside it.

    Read at the resolver, because that is where the gap was: a bare "when"
    with no offset becomes a one-off SCHEDULE, and its quiet-hours rule would
    move a midnight fire whatever the clock said.
    """
    from solus import agent as ag
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo as _ZI
    tz = "Asia/Calcutta"
    now = _dt(2026, 12, 17, 6, 30, tzinfo=_ZI(tz)).timestamp()
    for phrase, want in (("at midnight", "00:00"), ("at noon", "12:00"),
                         ("midnight", "00:00")):
        got = ag._parse_when(phrase, tz, now=now)
        assert got, (phrase, got)
        hm = _dt.fromtimestamp(got[1], _ZI(tz)).strftime("%H:%M")
        assert hm == want, (phrase, hm)
        assert sorted(ag._clock_candidates(f"remind me in 1 day {phrase} to x",
                                           tz, now)) == [want], phrase
    # AND THE GUARD SEES IT: an offset that disagrees with midnight refuses.
    app, srv = make_app(tmp_path / "both", [])
    ctx = tools.ToolContext(app.cfg, app.store)
    tok = ag._TURN_TEXT.set("remind me in 1 day at midnight to check the box")
    try:
        out2 = run(tools.run_tool(
            "set_reminder", {"text": "check the box", "minutes": 1440,
                             "when": "at midnight"},
            ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
    srv.stop()
    assert out2.startswith("error") and "00:00" in out2, out2
    assert app.store.reminders_upcoming(5) == [], "a row was written"



def test_the_resolver_reads_a_clock_said_in_words(tmp_path):
    """THE SETTER LEARNS THE WORDS, AND THE GUARD INHERITS THEM (gate 3,
    12-17). _parse_when read digits only, so "at nine" was not a time to it at
    all - which made the guard that asks it blind in the same place, and let
    "remind me in 1 day at nine" set with the offset winning silently. The
    words are taught to the RESOLVER, not to a second list beside it.

    Every word form is a refusal case against a disagreeing offset, so this
    file can never again be green while a word form sets silently.
    """
    from solus import agent as ag
    forms = {
        "remind me in 1 day at nine to call the bank": "09:00",
        "remind me in 1 day at nine pm to call the bank": "21:00",
        "remind me in 1 day at nine in the morning to call the bank": "09:00",
        "remind me in 1 day at half nine to call the bank": "09:30",
        "remind me in 1 day at half past nine to call the bank": "09:30",
        "remind me in 1 day midday to call the bank": "12:00",
        "remind me in 1 day at quarter past nine to call the bank": "09:15",
        "remind me in 1 day at quarter to nine to call the bank": "08:45",
        "remind me in 1 day at nine thirty to call the bank": "09:30",
        "remind me in 1 day at noon to call the bank": "12:00",
        "remind me in 1 day at midnight to call the bank": "00:00",
    }
    for i, (ask, want) in enumerate(forms.items()):
        app, srv = make_app(tmp_path / f"w{i}", [])
        ctx = tools.ToolContext(app.cfg, app.store)
        tok = ag._TURN_TEXT.set(ask)
        try:
            out = run(tools.run_tool(
                "set_reminder", {"text": "call the bank", "minutes": 1440},
                ctx, app=app))
        finally:
            ag._TURN_TEXT.reset(tok)
        srv.stop()
        assert out.startswith("error"), (ask, out)
        assert want in out, (ask, want, out)
        assert "1440" in out, (ask, out)
        assert app.store.reminders_upcoming(5) == [], (ask, "a row was written")
    # ONE AGREEMENT CASE: the offset lands on the same minute the words name,
    # so there is nothing to ask about and the reminder is set.
    from datetime import timedelta
    app, srv = make_app(tmp_path / "agree", [])
    ctx = tools.ToolContext(app.cfg, app.store)
    now = app._local_now()
    target = now.replace(hour=9, minute=0, second=0, microsecond=0)
    if target <= now:
        target = target + timedelta(days=1)
    # CEIL, not floor: the guard compares the offset's HH:MM, and flooring
    # would land on 08:59 whenever the seconds are non-zero.
    import math
    mins = int(math.ceil((target - now).total_seconds() / 60.0))
    tok = ag._TURN_TEXT.set(f"remind me in {mins} minutes at nine to call")
    try:
        out = run(tools.run_tool(
            "set_reminder", {"text": "call", "minutes": mins}, ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
    srv.stop()
    assert not out.startswith("error"), out
    assert app.store.reminders_upcoming(5), out


def test_the_offset_is_the_sum_he_said(tmp_path):
    """HIS WORDS ARE THE ARITHMETIC (12-17). _relative_minutes matched one
    "<qty> <unit>" and stopped, so "in 1 hour 30 minutes" read 60: the thirty
    minutes he said, dropped without a word, and the row built from it. It read
    digits and a nine-word list, so "in forty five minutes" read nothing at all
    and the model's number stood.

    The offset is now a sum of the parts he said, and the number words people
    actually use are read. The tool case pins the thing that matters: the model
    offers sixty, he said ninety, and the row is ninety.
    """
    from solus import agent as ag
    cases = {
        "remind me in an hour and a half to stretch": 5400,
        "remind me in half an hour to stretch": 1800,
        "remind me in 1 hour 30 minutes to stretch": 5400,
        "remind me in 2 and a half hours to stretch": 9000,
        "remind me in a day and a half to stretch": 129600,
        "remind me in 1.5 hours to stretch": 5400,
        "remind me in forty five minutes to stretch": 2700,
        "remind me in twenty five minutes to stretch": 1500,
        "remind me in a couple of hours to stretch": 7200,
        "remind me in two days to stretch": 172800,
        "remind me in 10 min to stretch": 600,
        "call mom tomorrow": None,
        "remind me in the morning to stretch": None,
    }
    for turn, want in cases.items():
        # SECONDS, NOT MINUTES (issue #361). The minute reader this used to
        # assert was deleted with the fix: it was dead code carrying the exact
        # bug #361 fixed, kept alive only by this test, and the obvious name
        # would have reintroduced it for the next caller.
        assert ag._relative_seconds(turn) == want, (turn, want,
                                                   ag._relative_seconds(turn))
    app, srv = make_app(tmp_path / "sum", [])
    ctx = tools.ToolContext(app.cfg, app.store)
    tok = ag._TURN_TEXT.set("remind me in 1 hour 30 minutes to stretch")
    try:
        out = run(tools.run_tool(
            "set_reminder", {"text": "stretch", "minutes": 60}, ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
    srv.stop()
    assert "90 min" in out, out
    assert app.store.reminders_upcoming(5), out


def test_the_longest_clock_window_wins(tmp_path):
    """THE RULE IS THE LONGEST WINDOW, NOT THE FIRST (gate 3, 12-17). "at nine
    thirty" also matches the window "at nine", and keeping both lets an offset
    that lands on 09:00 AGREE with a sentence that says 09:30 - the setter
    reads one of the two and calls it settled. Changing "longest wins" to
    "first wins" left every other test green, because 09:30 appears in the
    refusal text either way.

    So this is the case that holds the rule: the offset lands on 09:00, the
    sentence says nine thirty, and the guard must refuse and name 09:30.
    """
    from solus import agent as ag
    import math
    from datetime import timedelta
    app, srv = make_app(tmp_path / "nine-thirty", [])
    ctx = tools.ToolContext(app.cfg, app.store)
    now = app._local_now()
    target = now.replace(hour=9, minute=0, second=0, microsecond=0)
    if target <= now:
        target = target + timedelta(days=1)
    mins = int(math.ceil((target - now).total_seconds() / 60.0))
    ask = f"remind me in {mins} minutes at nine thirty to call the bank"
    tok = ag._TURN_TEXT.set(ask)
    try:
        out = run(tools.run_tool(
            "set_reminder", {"text": "call the bank", "minutes": mins},
            ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
    srv.stop()
    assert out.startswith("error"), (ask, out)
    assert "09:30" in out, (ask, out)
    assert app.store.reminders_upcoming(5) == [], "a row was written"


def test_a_polite_ask_is_a_request_and_the_time_question_is_asked_of_the_resolver():
    """TWO LISTS BESIDE THE RESOLVER (main 12-17, gate 7's step).

    The request gate refused "can you remind me at 6 to call mom" - a modal
    opener with no question mark, the commonest way he asks - so the
    deterministic lane never saw it. A modal followed by "you" and a request
    cue is a request; a modal followed by "my" is a question about a reminder
    that exists, and those still refuse.

    And "does his sentence carry a time" was a regex with its own word-number
    list, one sentence away from the next miss. It is now put to the resolver:
    an offset by _relative_minutes, a clock by _clock_candidates.
    """
    from solus import agent as ag
    for ask in ("remind me at 6 to call mom",
                "can you remind me at 6 to call mom",
                "could you remind me tomorrow at 9 to call the bank",
                "can you set a reminder for 6 to call mom",
                "would you remind me at 6pm to leave"):
        assert ag._is_a_reminder_request(ask), ask
    for ask in ("what is my reminder at 12:30 every day?",
                "can my reminder at 12:30 be moved?",
                "cancel my reminder at 12:30 every day",
                "reminders at 12:30 every day annoy me",
                "I already have a reminder at 12:30 every day"):
        assert not ag._is_a_reminder_request(ask), ask
    for turn in ("remind me in an hour to call the electrician",
                 "remind me in forty five minutes to call the bank",
                 "remind me at nine to call mom",
                 "remind me at half past nine to call mom"):
        assert ag._turn_has_a_time(turn), turn
    for turn in ("remind me to check the box", "call mom tomorrow"):
        assert not ag._turn_has_a_time(turn), turn


def test_a_time_he_said_reaches_the_tool_without_the_model(tmp_path):
    """THE MODEL IS NOT BETWEEN HIM AND HIS OWN WORDS (main 12-17).

    "remind me tomorrow at 6 to call mom" and "remind me tomorrow at 18:00 to
    call mom" both refused with "he named a day but gave no time" while
    "tomorrow at 6pm" scheduled: the tool only knew a clock if the MODEL passed
    the phrase, and the day-but-no-clock guard read digits-with-am/pm, so a
    24-hour clock and a bare hour were both invisible.

    Three fixes, driven here with the model passing no when at all:
    the guard asks the resolver; a bare hour after a day word reads the
    one-off pm-if-ahead rule (tomorrow 6 -> 18:00, and the ack names it);
    and the tool resolves his phrase itself, the way the schedule path does.
    """
    from solus import agent as ag
    for i, (ask, want) in enumerate((
            ("remind me tomorrow at 6 to call mom", "18:00"),
            ("remind me tomorrow at 18:00 to call mom", "18:00"),
            ("remind me tomorrow at 6pm to call mom", "18:00"))):
        app, srv = make_app(tmp_path / f"t{i}", [])
        ctx = tools.ToolContext(app.cfg, app.store)
        tok = ag._TURN_TEXT.set(ask)
        try:
            out = run(tools.run_tool("set_reminder", {"text": "call mom"},
                                     ctx, app=app))
        finally:
            ag._TURN_TEXT.reset(tok)
        srv.stop()
        assert not out.startswith("error"), (ask, out)
        assert "gave no time" not in out, (ask, out)
        assert want in out, (ask, out)
    # the bare hour after a day word is the one-off rule, at the resolver
    from datetime import datetime
    from zoneinfo import ZoneInfo
    tz = "Asia/Calcutta"
    now = datetime(2026, 12, 17, 6, 30, tzinfo=ZoneInfo(tz)).timestamp()
    _e, due, _c = ag._parse_when("tomorrow 6", tz, now=now)
    assert datetime.fromtimestamp(due, ZoneInfo(tz)).strftime("%H:%M") == \
        "18:00"
    # twelve is the hour the rule cannot settle, and it still asks
    try:
        ag._parse_when("tomorrow 12", tz, now=now)
    except ag._WhenError as e:
        assert "midnight or noon" in str(e), str(e)
    else:
        raise AssertionError("tomorrow 12 did not ask")


def test_a_cadence_is_his_or_it_is_not_set(tmp_path):
    """THE CADENCE GUARD HAD TWO HOLES, AND BOTH WERE LIVE (main 12-17).

    One refused a cadence he stated: "remind me every day at nine to stretch"
    came back "his message gives no time and no cadence", because the
    recurrence reader knew "at 9" and not "at nine" - the word-clock hole
    again, one layer up.

    The other let an invented cadence through: "remind me tomorrow at nine"
    set the model's "daily at 9" as a DAILY cron. He asked for tomorrow and got
    every day, through the door built for a different case.

    A cadence in his own words is the only thing that makes a cadence his.
    """
    from solus import agent as ag
    # EVERY CADENCE CASE ASSERTS THE RESOLVED TIME, not just that no error
    # came back: a cadence that fires at the wrong hour is the same harm as
    # one that fires on the wrong days, and a test that only checks "no
    # error" agrees with the product instead of pinning the property.
    cases = (("remind me every day at nine to stretch", "daily at 9",
              "0 9"), ("remind me every day at 9am to stretch", "daily at 9",
                       "0 9"),
             ("remind me every day at half past nine to stretch",
              "daily at 9", "30 9"),
             ("remind me every day at nine pm to stretch", "daily at 9",
              "0 21"),
             ("remind me tomorrow at nine to stretch", "daily at 9", None),
             ("remind me at nine to stretch", "daily at 9", None),
             ("remind me at 9 to stretch", "daily at 9", None))
    for i, (ask, when, cron) in enumerate(cases):
        app, srv = make_app(tmp_path / f"c{i}", [])
        ctx = tools.ToolContext(app.cfg, app.store)
        tok = ag._TURN_TEXT.set(ask)
        try:
            out = run(tools.run_tool("set_reminder",
                                     {"text": "stretch", "when": when},
                                     ctx, app=app))
        finally:
            ag._TURN_TEXT.reset(tok)
        srv.stop()
        if cron:
            assert not out.startswith("error"), (ask, out)
            assert f"cron {cron} * * *" in out, (ask, cron, out)
        else:
            assert out.startswith("error"), (ask, out)
            assert "no cadence" in out, (ask, out)


def test_a_reminder_he_set_at_midnight_fires_at_midnight(tmp_path):
    """QUIET HOURS PROTECT HIM FROM US, NOT FROM HIMSELF (owner ruling 12-17).

    "remind me at midnight" became a one-off SCHEDULE because the time carried
    no offset, and a schedule holds for quiet hours - so the ack said 00:00
    and the fire was 07:00. A reminder-shaped ask is a reminder whatever the
    time looks like: it takes the reminder lane, and the scheduler's existing
    exemption for reminder rows means quiet hours do not move it.

    Both halves are pinned here: the midnight reminder is a reminder row due
    00:00 with the result naming 00:00, and a proactive line at 03:00 is still
    held.
    """
    from solus import agent as ag
    app, srv = make_app(tmp_path / "mid", [])
    ctx = tools.ToolContext(app.cfg, app.store)
    tok = ag._TURN_TEXT.set("remind me at midnight to check the box")
    # MIDNIGHT IS HIS MIDNIGHT (12-19): the row is due 00:00 in cfg.timezone,
    # and this assertion used to read it with time.localtime - the box's
    # clock - so it passed on his IST laptop and read 18:30 on a UTC box. The
    # set runs with the process in a zone that is NOT his, and the due is read
    # in his zone, so a product that went back to the box's clock reds on
    # every box instead of only on the UTC one.
    with _process_zone("UTC"):
        try:
            out = run(tools.run_tool(
                "set_reminder", {"text": "check the box",
                                 "when": "at midnight"},
                ctx, app=app))
        finally:
            ag._TURN_TEXT.reset(tok)
    srv.stop()
    assert not out.startswith("error"), out
    assert "00:00" in out, out
    rows = app.store.reminders_upcoming(5)
    assert rows, out
    assert _his_hm(app, rows[0]["due"]) == "00:00"
    # it is a REMINDER, not a schedule: the schedule lane is what quiet hours
    # hold, and this ask must not be in it
    assert app.store.schedules_all() == []
    # the reminder lane has no quiet-hours gate at all (the gate is in the
    # SCHEDULES loop), so a reminder row due at 00:00 fires at 00:00
    import inspect
    assert "quiet" not in inspect.getsource(ag.Solus._fire_reminder).lower()
    # BOTH HALVES: a proactive line in the same quiet window is still held
    app2, srv2 = make_app(tmp_path / "pro", [{"content": "all quiet"}])
    app2.cfg.heartbeat_minutes = 1
    app2.cfg.quiet_start, app2.cfg.quiet_end = 0, 24   # always quiet
    assert app2._in_quiet_hours()
    run(app2._heartbeat_once())
    assert srv2.requests == [] and app2.tg.sent == []
    srv2.stop()
