"""An explicit one-shot duration is a time, in seconds (issue #361).

The phone lane asked "remind me in 90 seconds to check the head build" and
then "set a reminder for 3 minutes from now: check the head build". Both calls
came back "error: his message gives no time. Ask him what time in one short
line, and never say it is set." - and the model obeyed it and asked him for a
time he had already given. No row was written either time.

The presence check asked the resolver, and the resolver read only minutes and
hours introduced by "in": "in 90 seconds" has a unit it did not know, and "for
3 minutes from now" has no "in" at all. _recurrence_from_turn answers None for
both, which is right for a function named recurrence - the one-shot path is
the only place this can be fixed.

WHAT THIS FILE PINS, in the words of the plan:

- through the app and the real tool, with a fixed clock, exactly one reminder
  per ask, due == now + 90 and now + 180, no schedule rows, and one grounded
  confirmation that asks no time question;
- seconds are kept, not rounded to a whole minute;
- the durations and clock times that already worked still work;
- genuinely untimed text is still refused, even when the model invents
  arguments for it;
- a phrase that IS a time but cannot be read ("in a bit") is reported as
  unresolved, not as him having given no time.
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app, run  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 21, 2, 10, tzinfo=IST)


def _drive(tmp_path, ask, steps):
    """One turn of the real app with a scripted model and his clock fixed."""
    queue = list(steps)

    def step(body):
        return queue.pop(0) if queue else {"content": "ok"}
    app, srv = make_app(tmp_path, {"front": [step],
                                   "worker": [lambda b: {"content": "ok"}]})
    app.cfg.timezone = "Asia/Calcutta"

    def _his_clock(ts=None):
        # THE FIXED CLOCK HONOURS AN INSTANT IT IS ASKED FOR. A constant that
        # ignores ts also freezes every formatter that reads a due time, so
        # the confirmation could name the wrong minute and this file would
        # not notice.
        return NOW if ts is None else datetime.fromtimestamp(ts, IST)
    app._local_now = _his_clock
    sent = []

    async def say(t, reply_to=None, **kw):
        sent.append(t)
        return True
    app._say = say
    events = []
    orig = app.trace
    app.trace = lambda e, **f: (events.append((e, f)), orig(e, **f))

    async def go():
        await app.handle({"text": ask, "message_id": 1})
        for _ in range(80):
            await asyncio.sleep(0.02)
    try:
        asyncio.run(go())
    finally:
        srv.stop()
    return app, events, sent


def _reminders(app):
    return [dict(r) for r in app.store.db.execute(
        "SELECT id, due, text FROM reminders").fetchall()]


def _schedules(app):
    return [dict(r) for r in app.store.db.execute(
        "SELECT id FROM schedules").fetchall()]


def _acks(sent):
    """The confirmation lines: the only ones that say a reminder was set."""
    return [s for s in sent if s.lower().startswith("reminder set")]


def test_ninety_seconds_is_a_time_and_the_row_lands_ninety_seconds_out(
        tmp_path):
    """THE REPORTED ASK, end to end. On main the tool refuses it and no row is
    written; this is the assertion that reds there."""
    app, events, sent = _drive(
        tmp_path, "remind me in 90 seconds to check the head build",
        [{"tool_calls": [("set_reminder", {"text": "check the head build"})]},
         {"content": "Set."}])
    rows = _reminders(app)
    assert len(rows) == 1, (rows, [e for e, _f in events][-12:])
    assert rows[0]["due"] == NOW.timestamp() + 90, (
        "seconds were rounded: " + str(rows[0]["due"] - NOW.timestamp()))
    assert rows[0]["text"] == "check the head build", rows[0]
    assert _schedules(app) == [], "a one-shot duration became a schedule"
    acks = _acks(sent)
    assert len(acks) == 1, ("exactly one confirmation, got: " + str(sent))
    assert "what time" not in acks[0].lower(), acks[0]
    assert "?" not in acks[0], acks[0]
    assert "90 seconds" in acks[0], (
        "the confirmation must not round 90 seconds away: " + acks[0])
    # THE CLOCK IN HIS OWN RULE: a literal "02:11" would pass on a 24-hour
    # rule and red on a 12-hour one, which is the box's - the assertion is
    # that the line names the row's own instant, formatted the way the app
    # formats every other reminder line.
    _due_hm = app._clock_hm(NOW.timestamp() + 90)
    assert _due_hm in acks[0], (
        "the confirmation does not name the due time %r: %r"
        % (_due_hm, acks[0]))


def test_three_minutes_from_now_is_a_time_and_the_row_lands_180_out(
        tmp_path):
    """THE SECOND REPORTED ASK. "for 3 minutes from now" has no "in", so the
    reader saw no offset at all."""
    app, events, sent = _drive(
        tmp_path, "set a reminder for 3 minutes from now: check the head build",
        [{"tool_calls": [("set_reminder", {"text": "check the head build"})]},
         {"content": "Set."}])
    rows = _reminders(app)
    assert len(rows) == 1, (rows, [e for e, _f in events][-12:])
    assert rows[0]["due"] == NOW.timestamp() + 180, (
        rows[0]["due"] - NOW.timestamp())
    assert rows[0]["text"] == "check the head build", rows[0]
    assert _schedules(app) == [], "a one-shot duration became a schedule"
    acks = _acks(sent)
    assert len(acks) == 1, ("exactly one confirmation, got: " + str(sent))
    assert "what time" not in acks[0].lower(), acks[0]
    assert "3 minutes" in acks[0], acks[0]
    _due_hm = app._clock_hm(NOW.timestamp() + 180)
    assert _due_hm in acks[0], (
        "the confirmation does not name the due time %r: %r"
        % (_due_hm, acks[0]))


def test_the_backstop_sets_both_reported_asks_when_the_model_makes_no_call(
        tmp_path):
    """THE PATH THAT WOULD HAVE SAVED THE TWO REPORTED ASKS.

    The two incidents were the model CALLING set_reminder and being refused.
    The other half is the model doing nothing at all: it answers "Sure." with
    no tool call, and _reminder_backstop is the only thing left. Its offset
    branch is the one #361 taught seconds, and until now that claim was
    structural - no test drove a turn with no tool call. Both reported asks
    are driven here that way, and the ack the backstop composes is checked by
    the instant it names.
    """
    app, events, sent = _drive(
        tmp_path / "ninety",
        "remind me in 90 seconds to check the head build",
        [{"content": "Sure."}])
    rows = _reminders(app)
    assert len(rows) == 1, (rows, [e for e, _f in events][-12:])
    assert rows[0]["due"] == NOW.timestamp() + 90, \
        rows[0]["due"] - NOW.timestamp()
    assert rows[0]["text"] == "check the head build", rows[0]
    assert _schedules(app) == [], "a one-shot duration became a schedule"
    # ONE MESSAGE, one ack in it: the backstop holds its line for the reply
    # path, which puts the model's own words beside it rather than sending
    # two messages for one ask.
    acks = _acks(sent)
    assert len(acks) == 1, sent
    assert sum(s.count("Reminder set for") for s in sent) == 1, sent
    assert "2:11 AM" in acks[0], acks[0]

    app, events, sent = _drive(
        tmp_path / "three",
        "set a reminder for 3 minutes from now: check the head build",
        [{"content": "Sure."}])
    rows = _reminders(app)
    assert len(rows) == 1, (rows, [e for e, _f in events][-12:])
    assert rows[0]["due"] == NOW.timestamp() + 180, \
        rows[0]["due"] - NOW.timestamp()
    # THE PHRASE AND ITS PUNCTUATION (12-21 review). Stripping "for 3 minutes
    # from now" out of "for 3 minutes from now: check the head build" left the
    # colon that held the sentence together, so the row read ": check the head
    # build". Both reported forms are asserted here on his own words, which is
    # what the row is for.
    assert rows[0]["text"] == "check the head build", rows[0]
    assert _schedules(app) == [], "a one-shot duration became a schedule"
    acks = _acks(sent)
    assert len(acks) == 1, sent
    assert "2:13 AM" in acks[0], acks[0]


def test_the_durations_and_clock_times_that_already_worked_still_work(
        tmp_path):
    """CONTROLS. The fix must not move what was already right: a minute
    offset, a spoken hour, and a clock time in his own words."""
    app, events, sent = _drive(
        tmp_path / "minutes", "remind me in 2 minutes to stretch",
        [{"tool_calls": [("set_reminder", {"text": "stretch"})]},
         {"content": "Set."}])
    rows = _reminders(app)
    assert len(rows) == 1 and rows[0]["due"] == NOW.timestamp() + 120, rows

    app, events, sent = _drive(
        tmp_path / "hour", "remind me in an hour to call the bank",
        [{"tool_calls": [("set_reminder", {"text": "call the bank"})]},
         {"content": "Set."}])
    rows = _reminders(app)
    assert len(rows) == 1 and rows[0]["due"] == NOW.timestamp() + 3600, rows

    app, events, sent = _drive(
        tmp_path / "clock", "remind me at 9pm to call mom",
        [{"tool_calls": [("set_reminder",
                          {"text": "call mom", "when": "at 9pm"})]},
         {"content": "Set."}])
    rows = _reminders(app)
    assert len(rows) == 1, rows
    assert rows[0]["due"] == NOW.replace(
        hour=21, minute=0, second=0, microsecond=0).timestamp(), rows
    assert _schedules(app) == [], "a clock reminder became a schedule"


def test_an_untimed_ask_is_still_refused_when_the_model_invents_a_time(
        tmp_path):
    """NO SUCCESS CLAIM WITHOUT A COMMITTED REMINDER. His message carries no
    time; the model's own minutes do not authorize a write."""
    app, events, sent = _drive(
        tmp_path, "remind me to check the box",
        [{"tool_calls": [("set_reminder",
                          {"text": "check the box", "minutes": 60})]},
         {"content": "Done - I set it for an hour from now."}])
    assert _reminders(app) == [], "an untimed ask wrote a row"
    assert not _acks(sent), ("a confirmation for a reminder that does not "
                             "exist: " + str(sent))
    assert any("what time" in s.lower() for s in sent), sent


def test_the_adjective_later_is_not_a_time_phrase(tmp_path):
    """ROW 93 REVIEW. "remind me to read the later chapter" names no time; the
    bare "later" in the split read it as one and the tool would have said it
    could not resolve the time in "later" - the original fault mirrored."""
    from solus import agent as ag
    from solus import tools
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    tok = ag._TURN_TEXT.set("remind me to read the later chapter")
    try:
        out = run(tools.run_tool("set_reminder",
                                 {"text": "read the later chapter"},
                                 ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
    srv.stop()
    assert out.startswith("error"), out
    assert "later" not in out, (
        "the adjective was read as the time phrase: " + out)
    assert "gives no time" in out.lower(), out
    assert app.store.reminders_upcoming(5) == []


def test_an_unreadable_time_is_reported_as_unresolved_not_omitted(tmp_path):
    """SEPARATE PARSE FAILURE FROM NO TIME GIVEN. "in a bit" is a time phrase
    he gave; the answer must not say he omitted it, and must not write a row.
    """
    from solus import agent as ag
    from solus import tools
    app, srv = make_app(tmp_path, [])
    ctx = tools.ToolContext(app.cfg, app.store)
    tok = ag._TURN_TEXT.set("remind me in a bit to check the box")
    try:
        out = run(tools.run_tool("set_reminder", {"text": "check the box"},
                                 ctx, app=app))
    finally:
        ag._TURN_TEXT.reset(tok)
    srv.stop()
    assert out.startswith("error"), out
    assert "in a bit" in out, out
    assert "couldn't resolve" in out.lower(), out
    assert "gives no time" not in out.lower(), (
        "a phrase was present; the tool must not say he gave no time: " + out)
    assert app.store.reminders_upcoming(5) == [], [
        dict(r) for r in app.store.reminders_upcoming(5)]


def test_the_reader_reads_seconds_and_refuses_a_bare_duration():
    """THE RESOLVER ITSELF, so a caller that only asks for minutes cannot
    quietly round the row."""
    from solus import agent as ag
    assert ag._relative_seconds(
        "remind me in 90 seconds to check the head build") == 90
    assert ag._relative_seconds(
        "set a reminder for 3 minutes from now: check the head build") == 180
    assert ag._relative_seconds("remind me in 2 minutes to stretch") == 120
    assert ag._relative_seconds("remind me in an hour to stretch") == 3600
    assert ag._relative_seconds("remind me in 1 hour 30 minutes to stretch") \
        == 5400
    assert ag._relative_seconds("remind me in forty five seconds to stretch") \
        == 45
    # a duration of the activity is not a time for the reminder
    assert ag._relative_seconds("remind me for 3 minutes to stretch") is None


def test_the_offset_phrase_leaves_no_separator_behind():
    """THE PHRASE AND THE PUNCTUATION HOLDING HIS SENTENCE TOGETHER (12-21
    review). Both reported forms through the stripper, plus the bare-duration
    control the plan keeps on purpose."""
    from solus import agent as ag
    assert ag._reminder_object(
        "remind me in 90 seconds to check the head build") \
        == "check the head build"
    assert ag._reminder_object(
        "set a reminder for 3 minutes from now: check the head build") \
        == "check the head build"
    # a bare "for 3 minutes" is how long the thing takes, so it stays
    assert ag._reminder_object("remind me for 3 minutes to stretch") \
        == "3 minutes to stretch"
    assert ag._relative_seconds("remind me in a bit to stretch") is None
    # "LATER" IS A TIME ONLY AS AN ADVERB (row 93 review): the bare word is
    # also the adjective, and "the later chapter" is a message with no time in
    # it - the split must not tell him it could not read the time in "later".
    assert ag._unresolved_time_phrase("remind me to read the later chapter") \
        is None
    assert ag._unresolved_time_phrase("a later version of the app") is None
    assert ag._unresolved_time_phrase("remind me later") == "later"
    assert ag._unresolved_time_phrase("remind me later to check the box") \
        == "later"
    assert ag._unresolved_time_phrase("remind me in a bit to check the box") \
        == "in a bit"
    assert ag._relative_seconds("call mom tomorrow") is None
    # and the presence check now says yes to both reported asks
    assert ag._turn_has_a_time(
        "remind me in 90 seconds to check the head build")
    assert ag._turn_has_a_time(
        "set a reminder for 3 minutes from now: check the head build")
    assert not ag._turn_has_a_time("remind me to check the box")
