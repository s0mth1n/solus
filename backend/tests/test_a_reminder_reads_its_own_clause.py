"""The time and the thing belong to the clause he asked in (main 12-21).

"I'll be there in 3 minutes, remind me to call Sam tomorrow" set a row three
minutes out, from the FIRST clause's offset, and built the row's text across
both clauses: "I'll be there , to call Sam". Two faults, one boundary: the
time belongs to the other clause, and the object of the reminder is not the
whole message.

THREE PATHS READ A TIME OUT OF HIS MESSAGE, and each is driven here:
set_reminder (the model's call), _reminder_backstop (which writes the row
whether or not the model calls the tool), and schedule_gated (whose
_when_from_turn override replaces the model's `when` for a job that runs
unattended later - a wrong reminder is annoying, a wrong scheduled job runs).

The reminder's day is tomorrow and its object is "call Sam". A bare day has no
clock in it, so nothing is set and he is asked for the time with the day he
named - the same question the tool already asks ("he named a day but gave no
time", owner ruling 12-11: never pick a boundary such as 2:30 AM). With a
clock in the same clause the row lands on the day he named, at that clock.
"""
import asyncio
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app, run  # noqa: E402

TZ = "Asia/Calcutta"
LATE = datetime(2026, 12, 21, 23, 47, tzinfo=ZoneInfo(TZ))
MORNING = datetime(2026, 12, 21, 9, 0, tzinfo=ZoneInfo(TZ))
CROSS = "I'll be there in 3 minutes, remind me to call Sam tomorrow"


def _drive(tmp_path, ask, steps, now):
    queue = list(steps)

    def step(body):
        return queue.pop(0) if queue else {"content": "ok"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}]})
    app.cfg.timezone = TZ
    app._local_now = lambda ts=None: now
    said = []

    async def say(t, reply_to=None, **kw):
        said.append(t)
        return 1
    app._say = say

    async def go():
        await app.handle({"text": ask, "message_id": 1})
        for _ in range(80):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    return app, said


def _rows(app):
    return [(r["text"], datetime.fromtimestamp(r["due"], ZoneInfo(TZ)))
            for r in app.store.reminders_upcoming(5)]


def test_a_bare_day_is_not_set_three_minutes_out(tmp_path):
    """The live sentence. The row is absent because "tomorrow" is a day and
    not a clock: what must not happen is the three-minute row from the other
    clause, and what he must get is the question with his own day in it."""
    app, said = _drive(tmp_path, CROSS, [{"content": "ok"}], LATE)
    assert _rows(app) == [], said
    assert any("What time tomorrow should I remind you?" in s
               for s in said), said
    assert not any("Reminder set" in s for s in said), said
    assert not any("I'll be there" in s for s in said), said


def test_the_clause_with_a_clock_sets_the_day_he_named(tmp_path):
    """The same boundary with a clock in the ask's clause: the row is the
    reminder's, on tomorrow at 9, and its text is the action alone."""
    app, said = _drive(
        tmp_path,
        "I'll be there in 3 minutes, remind me to call Sam tomorrow at 9am",
        [{"content": "ok"}], LATE)
    rows = _rows(app)
    assert len(rows) == 1, said
    text, due = rows[0]
    assert text == "call Sam", rows
    assert (due.day, due.hour, due.minute) == (22, 9, 0), rows


def test_the_tool_takes_the_clock_from_the_clause(tmp_path):
    """Path 1 with two clocks in the message: the tool read the leftmost
    "at 6pm" out of the meeting clause and set the reminder there, an hour and
    a half before the 9pm he asked for."""
    from solus import agent as ag
    from solus import tools as T
    app, srv = make_app(tmp_path, [])
    app.cfg.timezone = TZ
    app._local_now = lambda ts=None: MORNING
    ctx = T.ToolContext(app.cfg, app.store)
    tok = ag._TURN_TEXT.set(
        "the meeting is at 6pm, remind me to call Sam at 9pm")
    try:
        out = run(T.run_tool("set_reminder", {"text": "call Sam"},
                             ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
    srv.stop()
    rows = _rows(app)
    assert len(rows) == 1, (out, rows)
    text, due = rows[0]
    assert text == "call Sam", rows
    assert (due.day, due.hour) == (21, 21), (out, rows)


def test_the_tool_reads_the_clause_he_asked_in(tmp_path):
    """Path 1, with the model passing no time at all: the tool must not take
    the other clause's three minutes, and must not invent the day's clock."""
    from solus import agent as ag
    from solus import tools as T
    app, srv = make_app(tmp_path, [])
    app.cfg.timezone = TZ
    app._local_now = lambda ts=None: LATE
    ctx = T.ToolContext(app.cfg, app.store)
    tok = ag._TURN_TEXT.set(CROSS)
    try:
        out = run(T.run_tool("set_reminder", {"text": "call Sam"},
                             ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
    srv.stop()
    assert "gave no time" in out, out
    assert app.store.reminders_upcoming(5) == [], out


def test_a_scheduled_job_is_not_moved_by_another_clause_clock(tmp_path):
    """Path 3: the override that lets HIS phrase beat the model's arithmetic
    read the whole message, so the other clause's 6pm replaced the 9pm he
    asked for. A job set for tonight fires by itself."""
    from solus import agent as ag
    app, srv = make_app(tmp_path, [])
    app.cfg.timezone = TZ
    app._local_now = lambda ts=None: MORNING
    tok = ag._TURN_TEXT.set(
        "the meeting is at 6pm, remind me to call Sam at 9pm")
    try:
        out = run(app.schedule_gated("at 6pm", "call Sam", None))
    finally:
        ag._TURN_TEXT.reset(tok)
    srv.stop()
    assert out.startswith("scheduled"), out
    row = app.store.db.execute(
        "SELECT next_due FROM schedules ORDER BY id DESC LIMIT 1").fetchone()
    due = datetime.fromtimestamp(row["next_due"], ZoneInfo(TZ))
    assert (due.day, due.hour) == (21, 21), (due, out)


def test_a_passed_clock_still_refuses_and_asks(tmp_path):
    """The behaviour both fixes follow, pinned at the turn: a clock that has
    passed is refused with a question and writes nothing."""
    app, said = _drive(tmp_path, "remind me at 5 to call Sam",
                       [{"tool_calls": [("set_reminder",
                                         {"text": "call Sam",
                                          "when": "at 5"})]},
                        {"content": "ok"}], LATE)
    assert _rows(app) == [], said
    assert any("One thing did not go through: 5pm today has passed - did you "
               "mean tomorrow at 5pm?" in s for s in said), said


# --- the fourth path: a refusal that did not stop the row (main 12-21) -----
# Measured live on 558f02e7: set_reminder was REFUSED ("he named a day but
# gave no time") and _reminder_backstop wrote a row anyway, three minutes out,
# from another clause's offset. The backstop exists for a turn where the model
# never called the tool; a refusal is the product's decision, and a row
# written after it undoes that decision.
MERGED = ("[2 messages, one thought]\n"
          "I will be there in 3 minutes, remind me to call Sam tomorrow\n"
          "remind me in -3 minutes to stretch")


def test_a_refused_tool_call_does_not_get_a_row_from_the_backstop(tmp_path):
    """The refusal and the row in one turn: the tool says no and the backstop
    writes it anyway."""
    app, said = _drive(
        tmp_path, "remind me in 3 minutes to call Sam tomorrow",
        [{"tool_calls": [("set_reminder", {"when": "in 3 minutes",
                                           "text": "call Sam"})]},
         {"content": "ok"}], LATE)
    assert _rows(app) == [], said
    assert not any("Reminder set" in s for s in said), said


def test_the_merged_burst_writes_no_row_and_never_speaks_its_marker(tmp_path):
    """The live burst, verbatim: two messages merged under a label, the tool
    refusing the second one, and a row whose text was the label plus both
    fragments - then that label read back to him in the confirmation."""
    app, said = _drive(
        tmp_path, MERGED,
        [{"tool_calls": [("set_reminder", {"when": "in 3 minutes",
                                           "text": "stretch"})]},
         {"content": "ok"}], LATE)
    assert _rows(app) == [], said
    assert not any("one thought" in s for s in said), said
    assert not any("Reminder set" in s for s in said), said
    assert any("What time tomorrow should I remind you?" in s
               for s in said), said


# --- a day that has already gone (main 12-21, from the live trace) ---------
# The control turn made two set_reminder calls, both ACCEPTED. The first,
# {"when": "yesterday at 5", "text": "call Sam"}, resolved to today 17:00 with
# no past check at all: the day word was dropped and the clock rolled forward.
def test_a_day_that_has_gone_is_refused_not_rolled_forward(tmp_path):
    app, said = _drive(
        tmp_path, "remind me for yesterday at 5 to call Sam",
        [{"tool_calls": [("set_reminder", {"when": "yesterday at 5",
                                           "text": "call Sam"})]},
         {"content": "ok"}], MORNING)
    assert _rows(app) == [], said
    assert any("yesterday has passed - did you mean today at 5pm?" in s
               for s in said), said
    assert not any("Reminder set" in s for s in said), said


def test_a_past_day_with_no_tool_call_also_writes_no_row(tmp_path):
    """The backstop path, with the model making no call at all."""
    app, said = _drive(tmp_path, "remind me for yesterday at 5 to call Sam",
                       [{"content": "ok"}], MORNING)
    assert _rows(app) == [], said
    assert any("yesterday has passed" in s for s in said), said


def test_a_past_word_that_is_not_the_day_is_left_alone():
    """The word only counts where a day is said: a reminder at 5 about
    something that happened yesterday is a reminder for today."""
    from solus import agent as ag

    def asked(msg):
        """What the ask lane asks: the clause he asked in, not the message."""
        return ag._past_day_asked(
            ag._ask_time_text(msg, TZ, MORNING.timestamp()))

    assert asked("remind me for yesterday at 5 to call Sam") == "yesterday"
    assert asked("remind me last friday at 9 to call Sam") == "last friday"
    assert asked("remind me at 5 to call Sam about yesterday") == ""
    assert asked("the meeting was yesterday, remind me at 5 to call Sam") == ""


def test_the_models_own_question_is_kept(tmp_path):
    """Suppress what is false, keep what is true: the false ack goes, and a
    question the model wrote is not replaced by a thinner one of ours."""
    app, said = _drive(
        tmp_path, "I will be there in 3 minutes, remind me to call Sam tomorrow",
        [{"tool_calls": [("set_reminder", {"when": "in 3 minutes",
                                           "text": "call Sam"})]},
         {"content": "What time tomorrow should I remind you - morning, "
                     "afternoon, or a specific hour?"}], LATE)
    assert _rows(app) == [], said
    assert any("morning, afternoon, or a specific hour?" in s for s in said), said
    assert not any("Reminder set" in s for s in said), said
    assert not any("I have not set anything yet" in s for s in said), said
