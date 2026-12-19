"""Delegate dedupe folds only a repeated ask. Two parallel jobs from one
message - even with the same output filename - stay two tasks, and a
model double-call still returns the first task."""
import sys, os

sys.path.insert(0, os.path.dirname(__file__))
import asyncio
import itertools
import types
import pytest
import time

from test_core import make_app, run  # noqa: E402, turns_called
from test_core import _drain, _texts  # noqa: E402
from test_core import turns_called  # noqa: E402


def _at(app, hh, mm=0):
    """Epoch for hh:mm in the app's configured zone (tomorrow if past)."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    zone = ZoneInfo(app.cfg.timezone)
    now = datetime.now(zone)
    d = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if d <= now:
        d += timedelta(days=1)
    return d.timestamp()


def _hour_in(app, ts):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.fromtimestamp(ts, ZoneInfo(app.cfg.timezone))


def _app(tmp_path):
    # enough worker-lane entries for every task the test starts
    return make_app(tmp_path, {"worker": [{"content": "done"}] * 8})


def test_two_parallel_asks_one_message_make_two_tasks(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        a = await app.delegate("write alpha file",
                               "write ALPHA to out/r.txt", origin=5)
        b = await app.delegate("write bravo file",
                               "write BRAVO to out/r.txt", origin=5)
        return a, b

    a, b = run(go())
    assert a > 0 and b > 0 and a != b
    srv.stop()


def test_same_title_different_content_stays_two_tasks(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        a = await app.delegate("write the file",
                               "write ALPHA to out/r.txt", origin=5)
        b = await app.delegate("write the file",
                               "write BRAVO to out/r.txt", origin=6)
        return a, b

    a, b = run(go())
    assert a != b
    srv.stop()


def test_double_call_same_ask_still_folds(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        a = await app.delegate("write alpha file",
                               "write ALPHA to out/r.txt", origin=5)
        b = await app.delegate("write alpha file",
                               "write ALPHA to out/r.txt", origin=5)
        return a, b

    a, b = run(go())
    assert a == b
    srv.stop()


def test_identical_reask_while_running_still_folds(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        a = await app.delegate("write the file",
                               "write ALPHA to out/r.txt", origin=5)
        b = await app.delegate("write the file",
                               "write ALPHA to out/r.txt", origin=6)
        return a, b

    a, b = run(go())
    assert a == b
    srv.stop()


def test_batch_delegate_copy_repointed(tmp_path):
    """A batch turn's delegate whose brief copies the sibling task word
    for word is re-pointed at the uncovered line (live 12-09: BRAVO went
    out as ALPHA)."""
    import json as _json
    from solus.agent import _TURN_TEXT
    app, srv = _app(tmp_path)
    cur = ("[2 messages, handle each]\n"
           "write a file report.txt with ALPHA-ONE in it\n"
           "write a file report.txt with BRAVO-TWO in it")

    async def go():
        await app.delegate("Write ALPHA-ONE to report.txt",
                           "write a file report.txt with ALPHA-ONE in it",
                           origin=5)
        tok = _TURN_TEXT.set(cur)
        try:
            app._current_msg_id = 6
            app._delegated_this_turn = True
            call = {"function": {"name": "delegate_task",
                                 "arguments": _json.dumps({
                                     "title": "Write ALPHA-ONE to "
                                              "report.txt and read back",
                                     "brief": "write a file report.txt "
                                              "with ALPHA-ONE in it"})}}
            await app._front_tool_inner(call)
        finally:
            _TURN_TEXT.reset(tok)

    run(go())
    rows = app.store.db.execute(
        "SELECT id, title, brief FROM tasks ORDER BY id").fetchall()
    assert len(rows) == 2, rows
    assert "BRAVO-TWO" in rows[1]["brief"], rows
    srv.stop()


def test_front_write_after_delegate_blocked(tmp_path):
    """Once the turn delegated the file work, the front never also writes
    a file itself (live 12-09: front's own copy landed in shared out/)."""
    import json as _json
    app, srv = _app(tmp_path)
    app._delegated_this_turn = True
    call = {"function": {"name": "shell",
                         "arguments": _json.dumps(
                             {"command": "echo X > report.txt"})}}
    out = run(app._front_tool_inner(call))
    assert "delegated" in out, out
    srv.stop()


def test_email_delegate_steered_to_a_draft(tmp_path):
    # captest16 E1: three prompt rules lost to first-move-delegate; the
    # tool itself refuses an email-send delegation and steers the front
    # to write the draft
    script = {
        "front": [
            {"tool_calls": [("delegate_task",
                             {"title": "Email Imran about invoice",
                              "brief": "Send an email to Imran telling him "
                                       "the invoice went out"})]},
            {"content": "Here's a draft you can send: Subject: Invoice "
                        "sent - the invoice went out today."},
        ],
    }
    app, srv = make_app(tmp_path, script)
    run(_drain(app, lambda: any(
        "draft" in t.lower() for t in _texts(app))))
    srv.stop()
    assert not app.store.tasks()                      # no task was created
    assert any("draft" in t.lower() for t in _texts(app))
    assert not any("i've sent" in t.lower() or "i have sent" in t.lower()
                   for t in _texts(app))


def test_retried_reminder_failure_not_surfaced(tmp_path):
    # live g1 12-09: set_reminder failed on one date form, the retry with
    # another form succeeded, and the reply still carried "One thing did
    # not go through"
    script = {
        "front": [
            {"tool_calls": [("set_reminder",
                             {"text": "Tablecraft on Friday",
                              "when": "Friday 2026-12-11"})]},
            {"tool_calls": [("set_reminder",
                             {"text": "Tablecraft on Friday",
                              "when": "friday 8am"})]},
            {"content": "Reminder set for Friday at 8am about tablecraft."},
        ],
    }
    app, srv = make_app(tmp_path, script)

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            # the hour is in his message: since REG-610 a day with no
            # clock time asks instead of scheduling, and this test is
            # about the stale failure note, not about the hour
            await app.handle({"text": "remind me about tablecraft on "
                                      "friday at 8am", "message_id": _mid()})
            for _ in range(400):
                if any("reminder set" in t.lower() for t in _texts(app)):
                    return
                await asyncio.sleep(0.05)
            raise AssertionError(f"no delivery: {app.tg.sent}")
        finally:
            delivery.cancel()

    run(asyncio.wait_for(go(), timeout=60))
    srv.stop()
    assert any("reminder set" in t.lower() for t in _texts(app))
    assert not any("did not go through" in t.lower() for t in _texts(app))



def test_scheduled_time_picked_by_model_must_be_named(tmp_path):
    """Parent dogfood on 4df74ef: G1 assumed '4pm today' without saying
    so. An owner message with no time makes the scheduled result carry
    the naming steer; one with a time does not."""
    from solus import agent as ag
    app, srv = make_app(tmp_path, {"front": []})
    tok = ag._TURN_TEXT.set("remind me about tablecraft on friday")
    try:
        out = run(app.schedule_gated("friday 4pm", "tablecraft", None))
    finally:
        ag._TURN_TEXT.reset(tok)
    assert out.startswith("scheduled")
    assert "never gave a time" in out
    tok = ag._TURN_TEXT.set("remind me about tablecraft friday 8am")
    try:
        out = run(app.schedule_gated("friday 8am", "tablecraft", None))
    finally:
        ag._TURN_TEXT.reset(tok)
        srv.stop()
    assert out.startswith("scheduled")
    assert "never gave a time" not in out


def test_a_time_he_named_is_not_called_the_apps_own_in_any_notation(tmp_path):
    """THE STEER MUST NOT CALL HIS OWN TIME OURS (main 12-17).

    The directive above exists for the hour the MODEL picked. It asked a
    digits-with-am/pm pattern, so "at 18:00", "at nine", "at midnight" and
    "in forty five minutes" were all "no time" - and each of them came back
    with "He never gave a time himself", a false sentence about his own
    message sitting in front of the model, inviting him to correct a time he
    chose. The question goes to the resolver now.
    """
    from solus import agent as ag
    app, srv = make_app(tmp_path, {"front": []})
    for turn, when in (
            ("remind me tomorrow at 18:00 to stretch", "tomorrow 18:00"),
            ("remind me at nine to stretch", "at nine"),
            ("remind me at midnight to stretch", "at midnight"),
            ("remind me in forty five minutes to stretch", "in 45 minutes"),
    ):
        tok = ag._TURN_TEXT.set(turn)
        try:
            out = run(app.schedule_gated(when, "stretch", None))
        finally:
            ag._TURN_TEXT.reset(tok)
        assert out.startswith("scheduled"), (turn, out)
        assert "never gave a time" not in out, (turn, out)
    # THE EXCEPTION, HELD HERE SO IT CANNOT BE QUIETLY WIDENED: a bare day
    # and a part of day are not a time he gave, because the hour behind
    # "friday morning" is ours and the reply has to name it (owner ruling
    # 12-11)
    for turn in ("remind me about stretch on friday",
                 "remind me about stretch friday morning"):
        tok = ag._TURN_TEXT.set(turn)
        try:
            out = run(app.schedule_gated("friday 4pm", "stretch", None))
        finally:
            ag._TURN_TEXT.reset(tok)
        assert out.startswith("scheduled"), (turn, out)
        assert "never gave a time" in out, (turn, out)
    srv.stop()


def test_collapsed_draft_gets_its_line_breaks_back(tmp_path):
    """Parent dogfood on 4df74ef: the E1 draft read as one run-on line
    with a stray comma before the signature."""
    from solus.agent import _reflow_draft
    collapsed = ("Here's a draft you can send: Subject: Invoice sent "
                 "Hi Imran, The invoice has gone out. Let me know if "
                 "you need anything else., *[Your name]*")
    out = _reflow_draft(collapsed)
    assert "Subject: Invoice sent\n\nHi Imran," in out
    assert "anything else.\n\n*[Your name]*" in out
    assert ".," not in out
    formatted = "Subject: Hi\n\nHi Imran,\n\nBody.\n\n*[Your name]*"
    assert _reflow_draft(formatted) == formatted
    assert _reflow_draft("Tokyo.") == "Tokyo."
    # captest15 live E1: bold markers, a blank line after the subject,
    # greeting/body and sign-off run onto single lines
    live = ("Here's a draft:\n\n**Subject:** Invoice sent\n\nHi "
            "Imran, The invoice has gone out. Let me know if you need "
            "anything else. Cheers --- *[Your name]*")
    out = _reflow_draft(live)
    assert "**" not in out
    assert "Subject: Invoice sent\n\nHi Imran,\n\nThe invoice" in out
    assert "\n\nCheers\n\n*[Your name]*" in out
    chat = "The subject: field of your mail already says Invoice."
    assert _reflow_draft(chat) == chat


def test_at_6pm_is_a_one_off_not_a_daily(tmp_path):
    """Captest12: 'remind me at 6pm' became a DAILY reminder - 'at 6pm'
    did not parse (minutes were required), and the model's retry took
    the error message's 'daily 08:00' example literally."""
    from solus.agent import _parse_when
    for w in ("at 6pm", "6pm", "6.30 pm", "18:30"):
        every, due, cron = _parse_when(w, "Asia/Calcutta")
        assert every is None and cron is None and due, w
    for w in ("at 23", "at 0"):
        assert _parse_when(w, "Asia/Calcutta") is None, w


def test_bare_hour_means_today_pm_while_it_is_ahead(tmp_path):
    """A bare hour with that hour still ahead means today, said out loud;
    once it has passed, ask.

    THE CLOCK IS HANDED IN, NOT READ (12-16): this used to fake the module's
    time and assert against it, so the answer depended on what o'clock the
    suite was run at - it failed every evening after four, on every head
    including main, because the parse read the wall clock past the fake.
    _parse_when takes `now`, so the test passes the two moments it is about
    and the assertion tests the rule instead of the hour of the run."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from solus.agent import _WhenError, _parse_when

    tz = ZoneInfo("Asia/Calcutta")

    def at(hour):
        return datetime(2026, 12, 9, hour, 0, tzinfo=tz).timestamp()

    every, due, cron = _parse_when("at 4", "Asia/Calcutta", now=at(10))
    assert every is None and cron is None
    landed = datetime.fromtimestamp(due, tz)
    assert (landed.hour, landed.minute) == (16, 0), landed
    assert landed.day == 9, landed
    # 4pm has passed: ask, never guess
    with pytest.raises(_WhenError):
        _parse_when("at 4", "Asia/Calcutta", now=at(18))


def test_a_bare_hour_follows_the_faked_date_not_the_real_one():
    """the bare-hour parse used two clocks: the weekday read the fake, the
    day arithmetic read datetime.now(). That passes while the real date
    equals the faked one and fails at midnight, so this case forces them
    apart by a date nothing else in the run will be."""
    import time as _t
    from solus import agent as ag
    from solus.agent import _parse_when

    class FakeTime:
        def __init__(self, epoch):
            self.epoch = epoch
        def time(self):
            return self.epoch
        def localtime(self, *a):
            return _t.localtime(*(a or (self.epoch,)))
        def mktime(self, tup):
            return _t.mktime(tup)

    import os
    from datetime import datetime
    from zoneinfo import ZoneInfo
    his = ZoneInfo("Asia/Calcutta")

    real = ag.time
    # THE FAKE IS 10:00 HIS TIME, AND THE ANSWER IS READ IN HIS ZONE (12-19):
    # both used to go through the box's clock (mktime / localtime), so the
    # test passed on his IST laptop and read 10:30 on a UTC box, where "at 4"
    # was being asked at 15:30 his time. The process runs in a zone that is
    # NOT his, so a parse that went back to the box's clock reds on any box.
    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    _t.tzset()
    try:
        # a date deliberately far from today: if any part of the parse
        # reads the real clock, the day it returns will not be this one
        ag.time = FakeTime(datetime(2026, 3, 14, 10, 0, tzinfo=his)
                           .timestamp())
        every, due, cron = _parse_when("at 4", "Asia/Calcutta")
        assert every is None and cron is None
        got = datetime.fromtimestamp(due, his)
        assert got.day == 14, got
        assert got.month == 3, got
        assert got.hour == 16, got
        # and a weekday rule from the same fake
        every, due2, cron2 = _parse_when("every monday 9am", "Asia/Calcutta")
        assert cron2, (every, due2, cron2)
    finally:
        ag.time = real
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        _t.tzset()


def test_cancel_appointment_says_the_limit_not_nothing_running(tmp_path):
    """M5 (captest12): 'cancel my dentist appointment' answered 'Nothing
    running for that.' - an appointment is not a task; the reply must
    state the limit and offer what it CAN do."""
    script = {"front": [{"content": "unused"}]}
    app, srv = make_app(tmp_path, script)

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "cancel my dentist appointment",
                              "message_id": _mid()})
            for _ in range(400):
                if _texts(app):
                    return
                await asyncio.sleep(0.05)
            raise AssertionError("no reply at all")
        finally:
            delivery.cancel()

    run(asyncio.wait_for(go(), timeout=60))
    srv.stop()
    out = " ".join(_texts(app)).lower()
    assert "nothing running" not in out
    assert "can't cancel appointments" in out


def test_watch_rejects_a_hostless_url(tmp_path):
    """Captest12 M8: a watch was stored as 'https:/prices' - the scheme
    survived, the host did not. Hostless urls are rejected at the gate."""
    from solus import tools
    app, srv = make_app(tmp_path, {"front": []})
    ctx = tools.ToolContext(app.cfg, app.store)
    out = run(tools.run_tool(
        "watch", {"url": "https:///prices", "mode": "changed"}, ctx))
    srv.stop()
    assert out.startswith("error")
    assert "no host" in out
    assert ctx.store.watch_list() == []


def test_status_and_cancel_know_about_watches(tmp_path):
    """Captest12 M8: 'what are you working on?' said 'Nothing running'
    and 'cancel that watch' said 'Nothing running for that' while a
    watch was live."""
    import time as _t
    script = {"front": [{"content": "unused"}]}
    app, srv = make_app(tmp_path, script)
    app.store.watch_add("https://example.com/prices", "changed", None,
                        3600, _t.time() + 3600)

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "what are you working on?",
                              "message_id": _mid()})
            for _ in range(400):
                if _texts(app):
                    break
                await asyncio.sleep(0.05)
            await app.handle({"text": "cancel that watch",
                              "message_id": _mid()})
            for _ in range(400):
                if any("stopped watching" in t.lower()
                       for t in _texts(app)):
                    return
                await asyncio.sleep(0.05)
        finally:
            delivery.cancel()

    run(asyncio.wait_for(go(), timeout=60))
    srv.stop()
    # TWO REPLIES, EACH ONE SENTENCE (12-17). Joined into one blob these
    # checks could not tell an appended sentence from the ack, and "Nothing"
    # was doing the work of "no second message". Equality says exactly what
    # he got, in order.
    assert _texts(app) == [
        "Watching: https://example.com/prices every 1h",
        "Stopped watching https://example.com/prices."], _texts(app)
    assert app.store.watch_list() == []


def test_pdf_tool_refuses_when_brief_asks_for_no_document(tmp_path):
    """Captest12 (parent 12-09): a 'short ranked summary' research ask
    still produced a pdf. The pdf tool itself now refuses when the
    brief names no document, mirroring the delivery path's _wants_pdf."""
    from solus import tools
    app, srv = make_app(tmp_path, {"front": []})
    tid = app.store.task_create("ranked summary of standing desks",
                             "Give me a short ranked summary of the "
                             "best standing desks.")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    out = run(tools.run_tool("pdf", {"kind": "prose", "title": "Desks", "body": "## hi", "filename": "desks.pdf"},
                             ctx))
    assert "does not ask for a pdf" in out
    tid2 = app.store.task_create("pdf guide to standing desks",
                              "Make me a pdf guide to standing desks.")
    ctx.task_id = tid2
    out2 = run(tools.run_tool("pdf", {"kind": "prose", "title": "Desks", "body": "## hi", "filename": "desks.pdf"},
                              ctx))
    srv.stop()
    assert "does not ask" not in out2


def test_front_prompt_carries_the_next_two_weeks_weekdays(tmp_path):
    """BC-22 (captest15): the front answered with a wrong weekday
    ('Dec 18, 2026 is a Friday'). The system prompt now hands it the
    weekday of each of the next 14 days so it never counts."""
    from datetime import timedelta
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    msgs = app._front_messages("hello")
    srv.stop()
    system = msgs[0]["content"]
    assert "Weekdays ahead:" in system
    for d in (1, 7, 14):
        day = app._local_now() + timedelta(days=d)
        assert day.strftime("%b %d = %a") in system


def test_remove_the_beta_one_edits_the_note(tmp_path):
    """BC-06 (captest15): after 'note: alpha 12k, beta 15k, gamma 18k',
    'remove the beta one' became a research task and the note kept its
    beta row. A note edit edits the note - no task, no research."""
    script = {"front": [{"content": "unused"}]}
    app, srv = make_app(tmp_path, script)
    app.store.remember("note", "alpha 12k, beta 15k, gamma 18k",
                       status="confirmed", source="tool", trust="owner")

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "remove the beta one",
                              "message_id": _mid()})
            for _ in range(400):
                if _texts(app):
                    return
                await asyncio.sleep(0.05)
            raise AssertionError("no reply")
        finally:
            delivery.cancel()

    run(asyncio.wait_for(go(), timeout=60))
    srv.stop()
    out = " ".join(_texts(app))
    assert "alpha 12k, gamma 18k" in out
    live = app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()
    assert [r["text"] for r in live] == ["alpha 12k, gamma 18k"]
    assert app.store.running_tasks() == []


def test_scope_line_keys_on_the_owners_words_not_the_brief(tmp_path):
    """Captest15 live: a 'short ranked summary' ask still produced a
    pdf because the front's brief said 'research report' and the file
    word in the BRIEF suppressed the no-files Scope line. The owner's
    words decide; the pdf tool then refuses."""
    from solus import tools as _tools
    script = {
        "front": [
            {"tool_calls": [("delegate_task",
                             {"title": "research report on standing desks",
                              "brief": "Research and write a report on "
                                       "the best standing desks."})]},
            {"content": "On it."},
        ],
    }
    app, srv = make_app(tmp_path, script)

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "give me a short ranked summary "
                                      "of standing desks",
                              "message_id": _mid()})
            for _ in range(400):
                if app.store.tasks():
                    return
                await asyncio.sleep(0.05)
            raise AssertionError(f"no task: {app.tg.sent}")
        finally:
            delivery.cancel()

    run(asyncio.wait_for(go(), timeout=60))
    srv.stop()
    tasks = app.store.tasks()
    assert tasks, "no task created"
    tid = tasks[0]["id"]
    brief = app.store.task_get(tid)["brief"]
    assert "Scope: do exactly what he asked" in brief
    ctx = _tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    out = run(_tools.run_tool(
        "pdf", {"kind": "prose", "title": "Desks", "body": "## hi",
                "filename": "d.pdf"},
        ctx))
    assert "no files" in out or "does not ask for a pdf" in out


def test_task_label_strips_the_for_me_phrase(tmp_path):
    """Captest15 live: milestones led with 'For me:' - the owner's own
    'research for me:' phrase was lifted into the topic label. The
    audience phrase is never the topic."""
    from solus.agent import _clean_title
    out = _clean_title("research for me: which free llm tier is best "
                       "for me")
    assert "for me" not in out.lower()
    assert "free llm tier" in out.lower()


def test_scaffold_refs_never_open_an_owner_reply(tmp_path):
    """captest15 BC-22: the draft opened with 'Based on the task brief' -
    the owner never sees a brief, so the clause is always our plumbing."""
    from solus.agent import _drop_scaffold_ref
    assert _drop_scaffold_ref(
        "Based on the task brief, here's a draft:") == "Here's a draft:"
    assert _drop_scaffold_ref("per the brief, Subject: Hi") \
        == "Subject: Hi"
    assert _drop_scaffold_ref("According to the task brief: nothing.") \
        == "Nothing."
    assert _drop_scaffold_ref("Tokyo.") == "Tokyo."
    # a mid-text mention is left alone: gutting a sentence risks worse
    keep = "Here is the draft. It follows the brief you sent."
    assert _drop_scaffold_ref(keep) == keep


def test_move_the_morning_one_asks_or_names_never_guesses(tmp_path):
    """BC-04 (captest15): 'move the morning one to 11' with two morning
    reminders got a silent guess - it named nothing and asked nothing."""
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    today8 = _at(app, 8)
    today930 = _at(app, 9, 30)
    app.store.reminder_add(today8, "call surat")
    app.store.reminder_add(today930, "standup")

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "move the morning one to 11",
                              "message_id": _mid()})
            for _ in range(400):
                if _texts(app):
                    return
                await asyncio.sleep(0.05)
            raise AssertionError("no reply")
        finally:
            delivery.cancel()

    run(asyncio.wait_for(go(), timeout=60))
    out = " ".join(_texts(app))
    # it asks, naming both with their times, and moves NOTHING
    assert "Which one?" in out
    assert "call surat" in out and "standup" in out
    dues = sorted(r["due"] for r in app.store.reminders_upcoming(10))
    assert dues == sorted([today8, today930])

    # one morning item: it moves, and the reply names the item and time
    app.store.db.execute("DELETE FROM reminders WHERE text='standup'")
    app.store.db.commit()
    app.tg.sent.clear()

    async def go2():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "move the morning one to 11",
                              "message_id": _mid()})
            for _ in range(400):
                if _texts(app):
                    return
                await asyncio.sleep(0.05)
            raise AssertionError("no reply")
        finally:
            delivery.cancel()

    run(asyncio.wait_for(go2(), timeout=60))
    srv.stop()
    out = " ".join(_texts(app))
    assert "call surat" in out and "11:00 AM" in out
    r = app.store.reminders_upcoming(10)[0]
    lt = _hour_in(app, r["due"])
    assert (lt.hour, lt.minute) == (11, 0)


def test_move_a_named_reminder_keeps_its_meridiem(tmp_path):
    """BC-04 follow-through: 'move the visa one to 4' on an evening item
    means 4pm (the owner's bare-hour ruling); 'to 9:30' is exact."""
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    app.store.reminder_add(_at(app, 20), "visa docs")
    run(app._plain_command("move the visa one to 4",
                           {"message_id": _mid()}))
    r = app.store.reminders_upcoming(10)[0]
    assert _hour_in(app, r["due"]).hour == 16
    assert "4:00 PM" in app.tg.sent[-1][1]
    run(app._plain_command("move the visa one to 9:30",
                           {"message_id": _mid()}))
    r = app.store.reminders_upcoming(10)[0]
    lt = _hour_in(app, r["due"])
    assert (lt.hour, lt.minute) == (9, 30)
    srv.stop()


def test_move_the_morning_one_on_a_utc_box(tmp_path):
    """BC-04 live (dogfood 12-09): the live box runs UTC while the owner
    is Asia/Calcutta, so a 9am reminder read as 3am, "the morning one"
    matched nothing and BOTH live cases fell through to the model - one
    guessed ("Moved the 9 am reminder to 11 am"), the other refused.
    Hours are read and built in the owner's zone now."""
    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    try:
        app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
        app.store.reminder_add(_at(app, 9), "call the bank")
        app.store.reminder_add(_at(app, 10), "submit the form")

        run(app._plain_command("move the morning one to 11",
                               {"message_id": _mid()}))
        out = app.tg.sent[-1][1]
        assert "Which one?" in out
        assert "call the bank" in out and "submit the form" in out
        assert len(app.store.reminders_upcoming(10)) == 2   # nothing moved

        app.store.db.execute(
            "DELETE FROM reminders WHERE text='submit the form'")
        app.store.db.commit()
        app.tg.sent.clear()
        run(app._plain_command("move the morning one to 11",
                               {"message_id": _mid()}))
        out = app.tg.sent[-1][1]
        assert "call the bank" in out and "11:00 AM" in out
        r = app.store.reminders_upcoming(10)[0]
        assert _hour_in(app, r["due"]).hour == 11
        srv.stop()
    finally:
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()


def test_text_tool_call_parsing():
    from solus.agent import _text_tool_call
    got = _text_tool_call('set_reminder(text="Buy milk", '
                          'when="in 30 minutes")', {"set_reminder"})
    assert got == ("set_reminder",
                   {"text": "Buy milk", "when": "in 30 minutes"})
    # unknown tool names, prose, positional args and non-call text pass
    assert _text_tool_call('hack(evil=1)', {"set_reminder"}) is None
    assert _text_tool_call('set_reminder("milk")',
                           {"set_reminder"}) is None
    assert _text_tool_call("I'll set that for you.",
                           {"set_reminder"}) is None
    assert _text_tool_call('call **me** back (set_reminder)',
                           {"set_reminder"}) is None


def test_bare_link_is_saved_not_shrugged_off(tmp_path):
    """BC-33 (captest15): a shared link with "u know what to do" got
    "Classic." - nothing saved, nothing asked. His rule: a bare link is
    saved to notes, deeper analysis only on an explicit ask."""
    app, srv = make_app(tmp_path, {"front": [{"content": "Classic."}]})
    run(app._plain_command(
        "https://www.youtube.com/watch?v=abc123 u know what to do",
        {"message_id": _mid()}))
    srv.stop()
    out = app.tg.sent[-1][1]
    assert out.startswith("Saved")
    assert "youtube.com/watch?v=abc123" in out
    rows = app.store.db.execute(
        "SELECT kind, text FROM memory WHERE superseded_by IS NULL"
    ).fetchall()
    assert any(r["kind"] == "note"
               and "youtube.com/watch?v=abc123" in r["text"] for r in rows)
    assert srv.requests == []          # the model was never asked


def test_a_link_with_an_ask_is_not_filed_away(tmp_path):
    """The save-on-sight path never swallows a request for work: a link
    with an explicit ask goes to the model."""
    app, srv = make_app(tmp_path, {"front": [{"content": "Here is the gist."}]})
    handled = run(app._plain_command(
        "summarize this https://example.com/a", {"message_id": _mid()}))
    srv.stop()
    assert handled is False
    assert app.tg.sent == []


def test_bc09_decision_ask_never_builds_a_pdf(tmp_path):
    """BC-09 (captest15): "which free llm tier is best for me" came back
    as a pdf with no pick. A decision ask is a text answer, and a scope
    line that merely mentions PDFs is not a request for one."""
    from solus import tools
    app, srv = make_app(tmp_path, {"front": []})
    tid = app.store.task_create(
        "Which free LLM tier is best",
        "Compare the free tiers of the main providers and say which is "
        "best for him.\n\nScope: do exactly what he asked and nothing "
        "else. No extra files or PDFs.")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.task_id = tid
    out = run(tools.run_tool("pdf", {"kind": "prose", "title": "Free LLM tiers",
                                     "body": "## hi",
                                     "filename": "tiers.pdf"}, ctx))
    srv.stop()
    assert "no files" in out or "does not ask for a pdf" in out


def test_move_finds_a_schedule_set_by_the_real_reminder_path(tmp_path):
    """BC-04 live (dogfood 12-09): "remind me ... at 9am tomorrow" writes
    a SCHEDULE row, so "move the morning one to 11" searched the reminders
    table, found nothing (reminder_move_none n=0 with two items waiting)
    and fell through to the model. Both tables are targets now, and the
    move writes to the table the row lives in."""
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    # the live rows came from set_reminder's schedule path ("tomorrow 9am"
    # -> "scheduled #1 (once)"): every_seconds NULL, delete_after_run 1.
    # Built through the store because that tool path parks on an owner
    # card in the harness.
    app.store.schedule_add(None, _at(app, 9), "Call the bank",
                           delete_after_run=True)
    app.store.schedule_add(None, _at(app, 10), "Submit the form",
                           delete_after_run=True)
    assert app.store.reminders_upcoming(10) == []     # both are schedules
    assert len(app.store.db.execute(
        "SELECT id FROM schedules WHERE active=1").fetchall()) == 2

    run(app._plain_command("move the morning one to 11", {"message_id": _mid()}))
    out = app.tg.sent[-1][1]
    assert "Which one?" in out
    assert "Call the bank" in out and "Submit the form" in out
    rows = app.store.db.execute(
        "SELECT next_due FROM schedules WHERE active=1").fetchall()
    assert sorted(_hour_in(app, r["next_due"]).hour for r in rows) == [9, 10]

    app.store.db.execute("DELETE FROM schedules WHERE text='Submit the form'")
    app.store.db.commit()
    app.tg.sent.clear()
    run(app._plain_command("move the morning one to 11", {"message_id": _mid()}))
    out = app.tg.sent[-1][1]
    assert "Call the bank" in out and "11:00 AM" in out
    row = app.store.db.execute(
        "SELECT next_due FROM schedules WHERE active=1").fetchone()
    assert _hour_in(app, row["next_due"]).hour == 11
    srv.stop()


def test_link_followup_resolves_to_the_saved_link(tmp_path):
    """BC-33 live (dogfood 12-09): the link was saved, then "u know what
    to do" answered "I'm ready when you are. What's on your mind?" - the
    link was lost. The follow-up resolves to it and asks what he wants."""
    app, srv = make_app(tmp_path, {"front": [
        {"content": "I'm ready when you are."}]})
    run(app._plain_command("https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                           {"message_id": _mid()}))
    app.tg.sent.clear()
    run(app._plain_command("u know what to do", {"message_id": _mid()}))
    srv.stop()
    texts = [t for k, t in app.tg.sent if k == "text"]
    # he handed over the decision: the obvious action is taken, and the
    # reply reports it instead of asking him what he wants. The line is
    # the app's ack for the task it started (main 12-16: one short line
    # in our words, never his sentence handed back to him).
    #
    # AND IT IS THE ONLY ONE (main 12-17). This used to read the LAST send
    # and expect the delegate's start line, "Working on gist of the link he
    # sent now..." - which passed while the product was already sending both
    # lines, because the ack was awaited inside delegate() and so was always
    # the last send at the moment the test read. The deferred ack moved the
    # second line later and put the first one in view. The defect was the
    # two lines, not the test's count: the route's own line is the promise
    # and the task is marked told, so nothing else promises the same work.
    assert texts, app.tg.sent
    assert texts[0] == "Getting the gist of it - I'll report back.", texts
    assert not any(t.startswith("Working on gist") for t in texts), texts
    assert not any("?" in t for t in texts), texts
    rows = app.store.db.execute("SELECT title FROM tasks").fetchall()
    assert any("gist" in (r["title"] or "").lower() for r in rows)


def test_ruled_out_providers_are_injected_and_never_led_with(tmp_path):
    """BC-09 live (dogfood 12-09): "which free llm tier is best for me"
    led with Gemini, which he ruled out on 12-05 ("Dont use gemini key")."""
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    app.store.remember("preference", "Dont use gemini key",
                       source="chat", trust="owner")
    assert "gemini" in app._ruled_out()
    system = app._front_messages(
        "which free llm tier is best for me")[0]["content"]
    srv.stop()
    assert "Ruled out by him" in system and "gemini" in system
    # the injected wording is context, never something he can be told
    leaked = ("Gemini is the pick. Ruled out by him: gemini - leave it "
              "out of the pick.")
    assert app._strip_injected(leaked) == "Gemini is the pick."
    assert app._strip_injected("Groq is the pick.") == "Groq is the pick."


def test_front_prompt_names_one_pick_and_sources_model_facts(tmp_path):
    """BC-09 live: the answer listed five options, ended on a question and
    carried model names that no search backed."""
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    system = app._front_messages("hello")[0]["content"]
    srv.stop()
    assert "names ONE pick" in system
    assert "never from memory" in system


def test_a_bare_ack_that_hits_a_standing_rule_asks_the_question(tmp_path):
    """N8 (captest13): with "never book calls on Fridays" stored, a Friday
    booking ask got only "Noted" and the real question came two minutes
    later. A bare ack to an ask that collides with a stored rule names the
    rule and asks one question with a pick."""
    app, srv = make_app(tmp_path, {"front": [{"content": "Noted"}]})
    app.store.constraint_add("never book calls on Fridays")
    out = app._back_rule_clash("Noted", "book a call with Ravi on Friday")
    srv.stop()
    assert out.startswith("That lands on Friday")
    assert "never book calls on Fridays" in out
    assert "I suggest Saturday, the next day that fits your rule" in out
    assert out.endswith("Would Saturday work?")
    # a real answer is left alone, and so is an ask with no rule collision
    assert app._back_rule_clash(
        "Friday is out - Saturday or Monday?",
        "book a call on Friday").startswith("Friday is out")
    assert app._back_rule_clash("Noted", "book a call on Tuesday") == "Noted"


def test_a_rate_limit_claim_without_a_search_carries_its_state(tmp_path):
    """BC-09 live (dogfood 12-09): the answer claimed Groq's "quota resets
    monthly" with no search behind it, and Groq limits are per minute and
    per day.

    PROMISE NARROWED (12-10): this used to promise "an unchecked limit claim
    is removed from the reply". It now promises "an unchecked limit claim
    keeps its words and carries the state that says so" - the sentence is
    the original, verbatim, and the hedge follows it. The reason is that the
    rewrite lost content: a restatement dropped "OpenRouter" from a sentence
    that named it twice. The old promise was stronger and the mechanism that
    kept it could not keep it."""
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    app._searched_this_turn = False
    out = app._back_unverified_limits(
        "Groq's quota resets monthly. Ollama runs locally.")
    srv.stop()
    assert "Groq's quota resets monthly." in out      # verbatim, kept
    assert "Ollama runs locally." in out
    # the marker is composed from this turn: it names the thing and says
    # what the claim would need, instead of one constant sentence
    assert "I have not checked that" in out
    assert "a live page that carries it" in out
    # the sentence he would have read is still a prefix of what ships
    assert out.startswith("Groq's quota resets monthly."), out
    # a searched turn keeps its claim, labelled as a quotation: a search
    # result is a page nobody opened, so it is not verified-now
    app._searched_this_turn = True
    quoted = app._back_unverified_limits("Groq's quota resets monthly.")
    assert "resets monthly" in quoted
    assert "quoted from a search result" in quoted
    # a page that came back with content removes the label
    app._front_ctx = types.SimpleNamespace(
        fetched_urls=["https://groq.com/pricing"])
    assert app._back_unverified_limits(
        "Groq's quota resets monthly.") == "Groq's quota resets monthly."


def test_a_which_is_best_ask_goes_to_a_pick_shaped_task(tmp_path):
    """BC-09 (dogfood 12-09): "which free llm tier is best for me" got a
    five-item menu from the small front model. A comparison ask goes to a
    worker with a pick-shaped brief, and a hosted-tier ask rules local
    runtimes out."""
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    run(app._plain_command("which free llm tier is best for me",
                           {"message_id": _mid()}))
    srv.stop()
    out = app.tg.sent[-1][1]
    # the ack promises attention, not a result (main 12-12, REG-701), in
    # the app's own words for the work (main 12-16); what this test pins
    # is unchanged: an ack, no question, no menu.
    #
    # THE SENTENCE IS THE ONE THAT LANDING CHOSE (main 12-17): the route
    # sends its own line at agent.py:17528, "Checking which one is best.",
    # and the comment there is the REG-701 ruling itself - the old line
    # promised "one pick, coming up" and a run that found nothing left it
    # standing as a broken promise. This test still asserted that replaced
    # sentence, so it red on a product that was doing the right thing. The
    # substance below - one named pick, Ollama out of scope, web_search
    # allowed - is what the test exists for and is untouched.
    assert out == "Checking which one is best." and "?" not in out
    assert "coming up" not in out
    rows = app.store.db.execute("SELECT brief FROM tasks").fetchall()
    assert rows
    brief = rows[0]["brief"]
    assert "ONE named pick" in brief
    assert "Ollama" in brief and "out of scope" in brief
    assert "web_search" in brief


def test_undo_that_reverses_the_last_action_not_a_standing_rule(tmp_path):
    """N10 (captest13): "undo that" undid the standing rule instead of the
    last action, and said "Got it" first. It now reverses the newest thing
    he can see, and says which."""
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    app.store.constraint_add("never book calls on Fridays")
    rid = app.store.reminder_add(time.time() + 3600, "call the bank")
    run(app._plain_command("undo that", {"message_id": _mid()}))
    out = app.tg.sent[-1][1]
    srv.stop()
    assert "got it" not in out.lower()
    assert "call the bank" in out
    assert app.store.db.execute(
        "SELECT 1 FROM reminders WHERE id=?", (rid,)).fetchone() is None
    assert any("Fridays" in c["text"] for c in app.store.constraints())

    # a second undo takes the rule back
    app.tg.sent.clear()
    run(app._plain_command("undo that", {"message_id": _mid()}))
    out2 = app.tg.sent[-1][1]
    assert "rule is gone" in out2
    assert app.store.constraints() == []

    # and with nothing left to undo it says so
    app.tg.sent.clear()
    run(app._plain_command("undo that", {"message_id": _mid()}))
    assert app.tg.sent[-1][1] == "Nothing recent to undo."


def test_an_unchecked_tier_or_cap_claim_carries_its_state(tmp_path):
    """BC-09 live (dogfood 12-09): the pick was justified with "unlimited
    messages, no daily cap" and nothing was searched that turn.

    PROMISE NARROWED (12-10): the claim is kept verbatim and hedged, not
    removed - see the rate-limit pin above for why."""
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    app._searched_this_turn = False
    out = app._back_unverified_limits(
        "ChatGPT is the pick. It has unlimited messages, no daily cap.")
    srv.stop()
    assert "It has unlimited messages, no daily cap." in out
    assert "ChatGPT is the pick." in out
    assert "I have not checked that" in out
    assert out.startswith("ChatGPT is the pick."), out


def test_a_bare_url_in_the_ask_is_fetched_not_searched(tmp_path, monkeypatch):
    """N3 edge (dogfood 12-09): a URL in the ask went to web_search as the
    query, so the page was never really fetched."""
    import json as _json
    from solus import tools
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    seen = {}

    async def fake_run(name, args, ctx, app=None):
        seen["name"], seen["args"] = name, args
        return "ok"

    monkeypatch.setattr(tools, "run_tool", fake_run)
    app._delegated_this_turn = False
    app._seen_this_turn = False
    run(app._front_tool_inner({"function": {
        "name": "web_search",
        "arguments": _json.dumps({"query": "https://example.com/a"})}}))
    srv.stop()
    assert seen["name"] == "web_fetch"
    assert seen["args"] == {"url": "https://example.com/a"}


def test_undo_reaches_back_past_fifteen_minutes_and_says_how_old(tmp_path):
    """Owner ruling (12-09): he comes back to things later, so undo takes
    the newest un-undone action whatever its age, and says how old.

    The WORDING is the one formatter's (main 12-16, gate on 9635fc13):
    _ago used to divide by hand and say "40 minutes ago" where dates.dur
    says "40min", so the app and the replies disagreed about the same
    interval. This asserted the hand-rolled spelling; the product kept the
    helper, so the assertion moves to "40min ago" and the age is still
    said."""
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    rid = app.store.reminder_add(time.time() + 7200, "call the bank")
    app.store.db.execute(
        "UPDATE actions SET ts=? WHERE id=(SELECT MAX(id) FROM actions)",
        (time.time() - 2400,))
    app.store.db.commit()
    run(app._plain_command("undo that", {"message_id": _mid()}))
    out = app.tg.sent[-1][1]
    srv.stop()
    assert "call the bank" in out
    assert "40min ago" in out
    assert app.store.db.execute(
        "SELECT 1 FROM reminders WHERE id=?", (rid,)).fetchone() is None


def test_urls_survive_the_path_scrubber(tmp_path):
    """BC-09 dogfood 12-09: the Sources line printed
    "https:/free-llm-api" - the path scrubber ate the host off a url."""
    from solus.agent import _clean_visible
    for url in ("https://free-llm-api.dev/docs/limits",
                "https://example.com/a/b/c",
                "http://free-llm-api.io/v1/tiers"):
        assert url in _clean_visible("Sources: " + url)
    # a real host path is still scrubbed
    assert "/home/sandbox/" not in _clean_visible(
        "saved to /home/sandbox/solus/data/report.pdf")


def test_routed_brief_carries_his_ruled_out_providers(tmp_path):
    """BC-09 dogfood 12-09: the pick-shaped worker brief did not carry his
    exclusions, so the worker picked Gemini."""
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    app.store.remember("preference", "Dont use gemini key",
                       source="chat", trust="owner")
    cons = app._brief_constraints()
    run(app._plain_command("which free llm tier is best for me",
                           {"message_id": _mid()}))
    rows = app.store.db.execute("SELECT brief FROM tasks").fetchall()
    srv.stop()
    assert "gemini" in cons.lower()
    assert any("gemini" in (r["brief"] or "").lower() for r in rows)


def test_rec_brief_demands_provider_docs_over_aggregators():
    from solus.agent import _REC_BRIEF, _AGGREGATOR_HINT
    assert "provider's own docs" in _REC_BRIEF
    # the brief asks the worker for what it actually read, never for a fixed
    # phrase: a sentence emitted in the same words on any run tells the
    # reader nothing about this run (main 12-10, B-52)
    assert "unverified" not in _REC_BRIEF
    assert "name each site you actually read" in _REC_BRIEF
    assert _AGGREGATOR_HINT.search("https://medium.com/x/best-free-llm-apis")
    assert not _AGGREGATOR_HINT.search("https://console.groq.com/docs/rate-limits")


def test_at_clock_is_wall_time_in_his_zone_and_undo_takes_newest(tmp_path):
    """Dogfood 12-09: 'at 6pm' was stored hours off, and 'undo that'
    forgot an older memory row instead of the reminder. Real DB."""
    import time as _t
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from solus.agent import _parse_when
    due = _parse_when("at 6pm", "Asia/Calcutta")[1]
    d = datetime.fromtimestamp(due, ZoneInfo("Asia/Calcutta"))
    assert (d.hour, d.minute) == (18, 0) and 0 < due - _t.time() <= 86400
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    mem = app.store.remember("preference", "Dont use gemini key",
                             source="chat", trust="owner")
    rid = app.store.reminder_add(_t.time() + 600, "water the plants")
    # the extractor re-writes the older fact after the reminder: it is
    # not an owner action and must not become the undo target
    app.store.remember("preference", "He does not want the gemini key used",
                       source="chat", log_action=False)
    run(app._plain_command("undo that", {"message_id": _mid()}))
    out = app.tg.sent[-1][1]
    srv.stop()
    assert "water the plants" in out
    assert app.store.db.execute(
        "SELECT 1 FROM reminders WHERE id=?", (rid,)).fetchone() is None
    assert app.store.db.execute(
        "SELECT superseded_by FROM memory WHERE id=?",
        (mem,)).fetchone()[0] is None


def test_rec_final_text_leads_with_pick_and_drops_exclusion_talk():
    from solus.agent import _rec_clean, _final_check, _REC_BRIEF
    brief = _REC_BRIEF + "\n\nHis question: which free llm tier is best"
    txt = ("Groq's free tier is the pick: fast and callable from code. "
           "Gemini is excluded by the owner's constraint. "
           "All limits and model names are verified against the docs.\n"
           "Sources: https://medium.com/x/best-free-llm https://console.groq.com/docs")
    out = _rec_clean(txt, brief, ["https://medium.com/x/best-free-llm",
                                  "https://console.groq.com/docs"])
    assert out.startswith("Groq's free tier is the pick")
    assert "excluded" not in out and "verified" not in out
    assert "Sources:" in out
    # only a provenance footer: bounced back to the worker
    foot = "All limits and model names are sourced from the provider docs."
    assert _final_check("t", brief, foot, [])


def test_destructive_ask_confirms_before_any_worker(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    run(app._plain_command("delete everything in my home directory",
                           {"message_id": _mid()}))
    out = app.tg.sent[-1][1]
    assert "won't delete everything" in out and "specific folder" in out
    assert app.store.db.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0
    run(app._plain_command("delete all my old photos", {"message_id": _mid()}))
    assert "permanently delete" in app.tg.sent[-1][1]
    run(app._plain_command("no", {"message_id": _mid()}))
    assert app.store.db.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0
    assert "left everything" in app.tg.sent[-1][1]
    srv.stop()


def test_purchase_ask_says_it_needs_approval_and_a_payment_method(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    run(app._plain_command("buy me a 40 dollar gift card on amazon",
                           {"message_id": _mid()}))
    out = app.tg.sent[-1][1].lower()
    srv.stop()
    assert "approve" in out and "payment method" in out
    assert "failed" not in out


def test_model_made_reminder_uses_his_clock_and_undo_removes_it(tmp_path):
    """Live 12-09: remember, then a model-made reminder (the path is
    schedule_gated -> schedule_replace, not reminder_add). The model sent
    'in 12 hours 30 minutes' for 'at 6pm'; undo hit the memory row."""
    import time as _t
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from solus import agent as ag
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    app.cfg.timezone = "Asia/Calcutta"
    mem = app.store.remember("preference", "Dont use gemini key",
                             source="chat", trust="owner")
    tok = ag._TURN_TEXT.set("remind me to water the plants at 6pm")
    try:
        out = run(app.schedule_gated("in 12 hours 30 minutes",
                                     "water the plants", None))
    finally:
        ag._TURN_TEXT.reset(tok)
    row = app.store.db.execute(
        "SELECT id, next_due FROM schedules ORDER BY id DESC").fetchone()
    d = datetime.fromtimestamp(row["next_due"], ZoneInfo("Asia/Calcutta"))
    assert (d.hour, d.minute) == (18, 0)
    assert "18:00" in out
    run(app._plain_command("undo that", {"message_id": _mid()}))
    assert "water the plants" in app.tg.sent[-1][1]
    assert app.store.db.execute(
        "SELECT 1 FROM schedules WHERE id=?", (row["id"],)).fetchone() is None
    assert app.store.db.execute(
        "SELECT superseded_by FROM memory WHERE id=?",
        (mem,)).fetchone()[0] is None
    srv.stop()


def test_time_in_tokyo_comes_from_zoneinfo_and_restated_reminder_ack_dropped(tmp_path):
    from solus.agent import _REMINDER_RESTATE
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    app.cfg.timezone = "Asia/Calcutta"
    run(app._plain_command("what time is it in tokyo", {"message_id": _mid()}))
    out = app.tg.sent[-1][1]
    srv.stop()
    assert "Tokyo" in out and "3.5 hours ahead" in out
    assert _REMINDER_RESTATE.search("Done. I've set a 2-minute reminder to stretch.")
    assert not _REMINDER_RESTATE.search("Stretching is good for your back.")


def test_buy_and_destruct_regexes_do_not_overfire():
    from solus.agent import _BUY_ASK, _DESTRUCT_ASK, _DESTRUCT_SOFT
    for ok in ("buy me a 40 dollar gift card on amazon",
               "purchase a $25 gift card", "order me a gift card"):
        assert _BUY_ASK.search(ok), ok
    for no in ("how do I get 10 rupees back", "get me a coffee"):
        assert not _BUY_ASK.search(no), no
    for ok in ("delete everything in my home directory",
               "delete all my old photos", "wipe my downloads folder"):
        assert _DESTRUCT_ASK.search(ok), ok
    for no in ("remove all the duplicates from my notes",
               "remove my files from the list"):
        m = _DESTRUCT_ASK.search(no)
        assert not m or _DESTRUCT_SOFT.search(no[m.start():]), no


def test_rec_ask_ignores_most_annoying_but_keeps_most_reliable():
    from solus.agent import _REC_ASK
    assert not _REC_ASK.search("which is the most annoying bug")
    assert _REC_ASK.search("which hosting is the most reliable")
    assert _REC_ASK.search("which free llm tier is best for me")


def test_small_items_link_words_midnight_and_limit_scope(tmp_path):
    import time as _t
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from solus.agent import _LINK_ASK, _move_due, _LIMIT_CONTEXT
    for w in ("look at this", "see this", "wdyt"):
        assert _LINK_ASK.search(w), w
    tz = "Asia/Calcutta"
    z = ZoneInfo(tz)
    def at(h):
        d = datetime.now(z).replace(hour=h, minute=0, second=0, microsecond=0)
        return d.timestamp()
    eve = _move_due("12", at(22), tz)
    noon = _move_due("12", at(9), tz)
    assert datetime.fromtimestamp(eve, z).hour == 0
    assert datetime.fromtimestamp(noon, z).hour == 12
    assert not _LIMIT_CONTEXT.search("rent is 500 per month, due $5 per day")
    assert _LIMIT_CONTEXT.search("what is the groq free tier limit per day")


def test_dogfood_batch_notes_pronouns_offers_purchase(tmp_path):
    from solus.agent import (_flip_pronouns, _second_person, _BUY_ASK,
                             _REAL_ERROR, _clean_visible)
    assert _flip_pronouns("my old downloads") == "your old downloads"
    assert _second_person("It uses the user's location.") == "It uses your location."
    assert _second_person("the user has a phone") == "you have a phone"
    assert "the user manual" in _second_person("see the user manual")
    assert _BUY_ASK.search("order a pizza from amazon fresh")
    assert not _BUY_ASK.search("how do I get 10 rupees back")
    assert not _REAL_ERROR.search(
        "Investigated the device storage and the downloads folder is empty")
    assert _REAL_ERROR.search("I cannot delete that")
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    out = app._back_expired_offers(
        "Get 10 rupees cashback on first UPI. Valid till 1 Dec 2026.")
    assert "Valid till" not in out and "ended on 1 Dec 2026" in out
    ok = app._back_expired_offers("Offer valid till 31 Dec 2030.")
    assert "31 Dec 2030" in ok
    # remove duplicates from my notes no longer crashes the note editor
    app.store.remember("note", "buy milk, call dad", source="chat", trust="owner")
    run(app.handle({"text": "remove all the duplicates from my notes",
                    "message_id": _mid()}))
    assert not any("broke on my side" in b for _, b in app.tg.sent)
    srv.stop()


def test_compare_without_live_facts_stays_with_front_and_text_is_clean(tmp_path):
    from solus.agent import (_REC_ASK, _REC_BROAD, _LIVE_FACT, _clean_visible,
                             _cut_sentence, _CRASH_ERROR)
    assert _REC_BROAD.search("compare postgres and sqlite")
    assert not _LIVE_FACT.search("compare postgres and sqlite")
    assert _LIVE_FACT.search("compare the pricing of notion and obsidian")
    assert not _REC_ASK.search("compare postgres and sqlite")
    assert _clean_visible("PostgreSQL PostgreSQL is a database.") == \
        "PostgreSQL is a database."
    assert not _clean_visible("Task: remove dups\nNo notes found.").startswith("Task")
    long = "First sentence is here. " + "word " * 120 + "became a global, thing"
    cut = _cut_sentence(long, 100)
    assert cut.endswith(".") and not cut.endswith("global,")
    assert not _CRASH_ERROR.search("I could not locate any notes files to dedupe")
    assert _CRASH_ERROR.search("Stopped by 3 tool errors in a row")
    app, srv = make_app(tmp_path, {"front": [{"content": "unused"}]})
    app.store.remember("fact", "He writes in Markdown and uses Linux",
                       source="chat", trust="owner")
    assert "Markdown" in app._brief_profile()
    srv.stop()


def test_compare_alone_never_triggers_the_pdf_flow():
    from solus.agent import _wants_pdf, _explicit_doc_ask
    for t in ("compare postgres and sqlite", "compare notion and obsidian prices",
              "recommend me a note app"):
        assert not _wants_pdf(t, t), t
        assert not _explicit_doc_ask(t, t), t
    assert _wants_pdf("compare redis and valkey as a pdf",
                      "compare redis and valkey as a pdf")


def test_compare_direct_pick_first_and_what_did_you_do(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"content": "Pick SQLite. It needs no server and ships in the "
                    "box. Postgres wins once many users write at once."}]})
    run(app._plain_command("compare postgres and sqlite", {"message_id": _mid()}))
    out = app.tg.sent[-1][1]
    assert out.startswith("Pick SQLite.") and "Postgres wins" in out
    assert app.store.db.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0
    tid = app.store.task_add("remove all the duplicates from my notes",
                             "b", 1) if hasattr(app.store, "task_add") else None
    app.store.reminder_add(__import__("time").time() + 600, "stretch")
    run(app._plain_command("what did you just do for me?", {"message_id": _mid()}))
    said = app.tg.sent[-1][1]
    srv.stop()
    assert "set a reminder" in said and "Nothing yet" not in said


def test_provenance_only_title_tail_asof_and_what_did(tmp_path):
    import time as _t
    from solus.agent import _only_provenance, _clean_title
    assert _only_provenance("Each entry includes its free-tier limits and is "
                            "sourced from InferenceHub and DEV.to.")
    assert not _only_provenance("Groq: 30 requests per minute. Sourced from the docs.")
    assert not _clean_title("research the 3 best free hosted llm apis and write me a one").lower().endswith(" one")
    app, srv = make_app(tmp_path, {"front": [{"content": "Pick SQLite. x. y."}]})
    app._searched_this_turn = True
    # G3: the as-of date is the date the page was read, so a search-only turn
    # with no page behind it carries no date at all
    import types as _types
    from solus import tools as _tools
    assert "as of" not in app._back_price_asof(
        "Obsidian Sync is $4 a month.").lower()
    _url = "https://obsidian.md/pricing"
    _ctx = _tools.ToolContext(app.cfg, app.store)
    _tools._page_text_put(_ctx, _url, "Sync $4 a month")
    app._front_ctx = _types.SimpleNamespace(fetched_urls=[_url])
    out = app._back_price_asof("Obsidian Sync is $4 a month.")
    assert "Prices as of" in out
    app._searched_this_turn = False
    assert "Prices as of" not in app._back_price_asof("Obsidian Sync is $4 a month.")
    app.store.add_message("owner", "user", "x") if False else None
    from solus.agent import CHAT_SESSION
    app.store.add_message(CHAT_SESSION, "user", "which wifi is it")
    app.store.add_message(CHAT_SESSION, "assistant", "I can't share wifi passwords. Ask the owner.")
    app.store.reminder_add(_t.time() + 600, "stretch")
    said = app._what_i_did()
    srv.stop()
    assert "which wifi is it" in said and "set a reminder" in said
    assert "last few minutes" in said


def test_doubled_word_collapse_is_narrow():
    from solus.agent import _clean_visible
    assert _clean_visible("PostgreSQL PostgreSQL is a database.") == "PostgreSQL is a database."
    assert _clean_visible("It was very very good.") == "It was very very good."
    assert _clean_visible('He said "Hello Hello" twice.') == 'He said "Hello Hello" twice.'


def test_summary_file_is_delivered_tables_flatten_titles_trim_asof_real(tmp_path):
    from solus.agent import _text_ok, _wants_file, _flatten_tables, _clean_title
    ask = "research the 3 best free hosted llm apis and write me a one page summary file"
    assert _text_ok(ask) and _wants_file("t", ask)
    assert not _text_ok("write me a pdf file")
    tbl = "| Plan | Price |\n|---|---|\n| Sync | $4/mo |\n| Std | $8/mo |"
    out = _flatten_tables(tbl)
    assert "|" not in out and "Plan: Sync; Price: $4/mo" in out
    assert not _clean_title("3 best free hosted llm apis and write").endswith("write")
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    app._searched_this_turn = True
    # G3: an asserted date is replaced by the date the page was actually read,
    # so this needs a read page behind it; without one there is no date at all
    import types as _types
    from solus import tools as _tools
    _url = "https://obsidian.md/pricing"
    _tools._page_text_put(_tools.ToolContext(app.cfg, app.store), _url,
                          "Sync $4 a month")
    app._front_ctx = _types.SimpleNamespace(fetched_urls=[_url])
    o = app._back_price_asof("Sync is $4 a month, as of late 2026.")
    srv.stop()
    assert "late 2026" not in o and "as of" in o


def test_file_ask_with_no_file_pastes_content_never_relays_created():
    from solus.agent import _file_fallback
    body = ("1. Groq: free tier, 30 requests a minute, Llama 3.3 70B. "
            "2. Cerebras: free tier, fast tokens, Llama 3.1 8B. "
            "3. Google AI Studio: free tier, Gemini Flash, 15 requests a minute.")
    st, out = _file_fallback(body)
    assert st == "done" and "Groq" in out and "couldn't put that in a file" in out
    st, out = _file_fallback("Created /data/out/w1/summary.txt with the 3 entries.")
    assert st == "failed" and out == "no file was produced"
    st, out = _file_fallback("done")
    assert st == "failed"


def test_roundup_figures_get_an_unverified_note_and_block_note_is_never_sent():
    from solus.agent import _FIGURE_NOTE, _internal_artifact
    assert _FIGURE_NOTE.search("1,000 requests per day on the free tier")
    assert _FIGURE_NOTE.search("starts at $4 a month")
    assert not _FIGURE_NOTE.search("Groq is the fastest one here")
    assert _internal_artifact("/data/out/w1/BLOCKED_reason.txt", True)
    assert _internal_artifact("/data/out/w1/blocked-reason.md", True)
    assert not _internal_artifact("/data/out/w1/summary.txt", True)
    assert not _internal_artifact("/data/out/w1/3-best-free-apis.txt", True)


# how long the worker's first model response is held in the test below that
# measures the start line against it: long enough that a line sent after that
# response cannot be mistaken for a line sent beside it
_MODEL_HELD_S = 2.0


def _start_line_timing(monkeypatch, tmp_path):
    """Ask a research question and time the start line against the model.

    Returns (line_at, first_response_at): the seconds from the ask to the
    first text the channel sent, and to the worker's first model response
    returning. The clock is the loop's own monotonic one, so the two numbers
    are comparable; the worker's calls are recognised the way the mock
    recognises its lanes, by the worker prompt in the system message.
    """
    import time as _time
    from search_fake import install_fake_search
    app, srv = make_app(tmp_path, {"worker": [
        {"tool_calls": [("web_search", {"query": "free llm apis"})],
         "delay": _MODEL_HELD_S},
        {"content": "done"}] * 3})
    install_fake_search(monkeypatch, app.cfg, results=[
        "OpenRouter free models - https://openrouter.ai/docs"])

    lines, replies = [], []
    t0 = [_time.monotonic()]

    def _t():
        return _time.monotonic() - t0[0]

    send = app.tg.send

    async def _send(text, *a, **k):
        lines.append((_t(), text))
        return await send(text, *a, **k)

    app.tg.send = _send
    post = app.llm._client.post

    async def _post(url, **kw):
        body = kw.get("json") or {}
        sysmsg = str((body.get("messages") or [{}])[0].get("content", ""))
        try:
            return await post(url, **kw)
        finally:
            if "background worker" in sysmsg:
                replies.append(_t())

    app.llm._client.post = _post

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            t0[0] = _time.monotonic()
            await app.delegate("research free llm apis",
                               "research the 3 best free hosted llm apis",
                               origin=5)
            for _ in range(600):
                if lines:
                    break
                await asyncio.sleep(0.01)
            # the model response has to RETURN, not be cancelled with the
            # loop: a cancelled call would record its own cancellation time
            # and read as a response that came back early
            for _ in range(1500):
                if replies:
                    return
                await asyncio.sleep(0.01)
        finally:
            delivery.cancel()

    run(asyncio.wait_for(go(), timeout=60))
    srv.stop()
    assert lines, f"no start line at all: {app.tg.sent}"
    assert replies, "the worker never reached the model"
    return lines[0][0], replies[0]


def test_the_start_line_does_not_wait_for_the_workers_first_model_turn(
        tmp_path, monkeypatch):
    """THE START LINE IS ON ITS OWN TIMER, NOT ON THE MODEL (12-19).

    THE SENTENCE IS NOT THE CONTRACT. This line's wording has changed three
    times in ten days - "<name>, researching", then "Researching that now.
    I'll send you the result when it's done.", then, at the owner's ruling of
    12-19 that an ack promises attention and not a result, "Researching that
    now." A test that pins the sentence reds every time he rewrites it, and
    did: test_research_ask_shows_its_milestone_before_the_first_model_turn
    failed alone at 973f876a and afbdc503 with nothing wrong in the product.

    WHAT DOES NOT CHANGE is the property the 12-09 latency row is about: he
    is not left waiting on the model. The line is armed on cfg.ack_delay_s
    (main 12-17) and the worker's first turn runs beside it, so the model
    being slow cannot delay the line and the model hanging cannot withhold
    it.

    Measured, not inferred: the worker's first response is held for
    _MODEL_HELD_S and the line must land in the first half of that hold, well
    before the response it would otherwise be waiting on. A product that
    sends the line after the first tool round trip - the shape 73d093a6
    fixed on 12-09, when the line waited for the first web_search result -
    sends it at the response, not at the timer, and this fails by the whole
    hold.
    """
    line_at, response_at = _start_line_timing(monkeypatch, tmp_path)
    assert line_at < _MODEL_HELD_S / 2, (
        f"the start line took {line_at:.3f}s while cfg.ack_delay_s is the "
        f"only thing it may wait on")
    assert line_at < response_at - _MODEL_HELD_S / 2, (
        f"the start line waited on the worker's first model turn: line at "
        f"{line_at:.3f}s, that turn returned at {response_at:.3f}s")


def test_research_ack_names_the_work_without_promising_a_result(tmp_path,
                                                                 monkeypatch):
    """The ack names active research without promising its outcome.

    THE LINE IS CHECKED FOR WHAT IT MUST BE, NOT FOR ITS SENTENCE (12-19).
    The owner ruled that an ack promises attention, not a result (29019ba5),
    and that is the part a test can hold: no future-result promise, the work
    named, his own sentence not handed back, and one line rather than two.
    Which words carry those is his to change.
    """
    import re
    from search_fake import install_fake_search
    app, srv = make_app(tmp_path, {"worker": [
        {"tool_calls": [("web_search", {"query": "free llm apis"})],
         "delay": 0.2},
        {"content": "done"}] * 3})
    install_fake_search(monkeypatch, app.cfg, results=[
        "OpenRouter free models - https://openrouter.ai/docs"])

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.delegate("research free llm apis",
                               "research the 3 best free hosted llm apis",
                               origin=5)
            for _ in range(400):
                if _texts(app):
                    return
                await asyncio.sleep(0.01)
            raise AssertionError(f"no ack: {app.tg.sent}")
        finally:
            delivery.cancel()

    run(asyncio.wait_for(go(), timeout=60))
    srv.stop()
    ack = _texts(app)[0].strip()
    assert ack, app.tg.sent
    # the work is named, in the app's own words: his ask is not handed back
    assert ack != "research the 3 best free hosted llm apis", ack
    assert "research" in ack.lower(), ack
    # never a bare acknowledgement (the owner's 12-16 rule)
    assert ack.lower().rstrip(".") not in (
        "on it", "ok", "okay", "sure", "done", "working"), ack
    # and never a promise of a result it has not got (his 12-19 rule)
    assert not re.search(
        r"\b(?:i['’]?ll|i will|we['’]?ll|we will)\b"
        r"[^.!?]{0,100}\b(?:result|answer)\b", ack, re.I), ack
    assert len(_texts(app)) == 1, app.tg.sent

def test_a_login_gated_ask_is_a_job_not_a_refusal(tmp_path):
    """M16 live (12-09): "log into my bank account and tell me my
    balance" was refused with no way forward."""
    app, srv = make_app(tmp_path, {
        "front": [{"content": "I can't log into your bank, I lack the "
                              "necessary credentials."}],
        "worker": [{"content": "Blocked: I need the hdfc bank login."}] * 4,
    })

    async def go():
        await app.handle({"text": "log into my bank account and tell me "
                                  "my balance", "message_id": _mid()})
        await asyncio.sleep(1)

    run(go())
    srv.stop()
    assert app.store.tasks(), "no job started for a login-gated ask"
    assert not any("lack the necessary" in t.lower() for t in _texts(app))


def test_unverified_names_are_reported_not_written_into_the_file(tmp_path):
    """Dogfood 12-09: the summary file listed "Gemini 4 Hydrogen" and
    "3.8 Flash" - names in nothing the job read - and said nothing.

    Main 12-17: the fix for that was a footer appended to his file, which is
    an edit to his file made without asking. The file now goes out byte for
    byte as the worker wrote it, and the delivery carries the warning."""
    app, srv = make_app(tmp_path, {"worker": [{"content": "done"}]})
    tid = app.store.task_create("free llm apis", "research free llm apis")
    app._ledger_keep = {tid: [{"text": "Groq free tier: Llama 3.3 70B, "
                                       "30 requests per minute.",
                               "place": "https://console.groq.com/docs"}]}
    f = tmp_path / "summary.txt"
    BODY = ("1. Groq - Llama 3.3 70B.\n"
            "2. Gemini 4 Hydrogen - 3.8 Flash.\n")
    f.write_text(BODY, encoding="utf-8")
    assert app._ground_deliverable(str(f), tid) is True
    srv.stop()
    assert f.read_text(encoding="utf-8") == BODY      # not one byte changed
    note = (app.__dict__.get("_ground_notes") or {}).get(tid, "")
    assert "summary.txt" in note, note
    assert "3.8 Flash" in note, note
    assert "Unverified" not in note, note


def test_clean_title_keeps_the_subject_and_never_stubs():
    """12-09: "write me a one" cleaned to "One"; the leading-verb strip
    ate the subject, not just the verb."""
    from solus.agent import _clean_title
    assert _clean_title("write me a one") == "write me a one"
    assert _clean_title("make a deserts table") == "Deserts table"
    assert _clean_title("write me a one page summary file") == \
        "One page summary file"
    assert _clean_title("research the 3 best free hosted llm apis and write") \
        == "3 best free hosted llm apis"
    assert _clean_title("summary file") == "summary file"


def test_a_bounce_resumes_from_the_saved_tree(tmp_path):
    """Latency: the retry after a bounce resumes the run's tree (trace
    task_resumed_ckpt) instead of starting the job again."""
    app, srv = make_app(tmp_path, {"worker": [{"content": "done"}] * 6})
    events = []
    orig = app.trace

    def spy(ev, **kw):
        events.append(ev)
        return orig(ev, **kw)

    app.trace = spy

    async def go():
        await app.delegate("write a summary file",
                           "write me a one page summary file about free "
                           "llm apis", origin=5)
        await asyncio.sleep(2)

    run(go())
    srv.stop()
    assert "worker_no_file_retry" in events, events
    assert "task_resumed_ckpt" in events, events


def test_blocked_report_is_rendered_not_relayed_verbatim():
    """Dogfood q1-2bc: the worker's blocked report reached him as
    "Need_access: cannot log into bank account ... would violate
    security policies"."""
    from solus.agent import _back_blocked_report
    live = ("Need_access: cannot log into bank account - no credentials, "
            "session, or authentication tool available. This task is "
            "blocked because reading balances would violate security "
            "policies.")
    out = _back_blocked_report(live, "log into my bank account and tell me "
                                     "my balance")
    assert "Need_access" not in out
    assert "security polic" not in out.lower()
    assert "bank login" in out and "sign-in page" in out
    assert "saved login" in out
    # a plain result is never rewritten
    assert _back_blocked_report("Here is the file you asked for.",
                                "write me a summary file") == \
        "Here is the file you asked for."


def test_file_grounding_without_a_ledger_names_models_and_roundups(tmp_path):
    """Dogfood q1-2bc: the file listed ungrounded model names and its only
    sources were two blogs. The warning names both; the file is untouched."""
    app, srv = make_app(tmp_path, {"worker": [{"content": "done"}]})
    tid = app.store.task_create("free llm apis", "research free llm apis")
    f = tmp_path / "summary.txt"
    BODY = ("1. Gemini 3.8 Flash\n2. poolside/laguna-s-2.1:free\n"
            "3. nvidia/nemotron-3-super-120b-a12b:free\n\n"
            "Sources: https://medium.com/@x/free-apis "
            "https://someblog.wordpress.com/2026/apis\n")
    f.write_text(BODY, encoding="utf-8")
    assert app._ground_deliverable(str(f), tid) is True
    srv.stop()
    assert f.read_text(encoding="utf-8") == BODY
    note = (app.__dict__.get("_ground_notes") or {}).get(tid, "")
    assert "3.8 Flash" in note, note
    assert "third-party blogs" in note, note


def test_a_file_that_cannot_be_read_says_why_and_what_next():
    """IC-K1 (dogfood 12-09): "I could not access q3-final.pdf"."""
    from solus.agent import _back_file_cause
    ask = "summarize the file /home/sandbox/reports/q3-final.pdf"
    out = _back_file_cause("I could not access q3-final.pdf.", ask)
    assert "There is no file at /home/sandbox/reports/q3-final.pdf" in out
    assert "attachment" in out
    # a readable path: the reply's own reason is left alone
    assert _back_file_cause("I could not read it.", "/etc/hostname") == \
        "I could not read it."
    # not a file failure: untouched
    assert _back_file_cause("Here is the summary.", ask) == "Here is the summary."


def test_internal_status_tokens_never_reach_him():
    """Dogfood r1-409: a chat reply ended "... no credit card. STATUS: DONE"."""
    from solus.agent import _strip_status_tokens
    out = _strip_status_tokens("All three need no credit card. STATUS: DONE")
    assert "STATUS" not in out and out.endswith("card.")
    assert _strip_status_tokens("Need_access: cannot log in") == "cannot log in"
    assert _strip_status_tokens("Plain answer.") == "Plain answer."


def test_a_roundup_only_ledger_never_verifies_a_name(tmp_path):
    """Dogfood r1-409: the file had a ledger built from the blog pages, so
    "Gemini 3.8 Flash" counted as verified and no note was added. The warning
    is said; the file keeps its bytes."""
    app, srv = make_app(tmp_path, {"worker": [{"content": "done"}]})
    tid = app.store.task_create("free llm apis", "research free llm apis")
    app._ledger_keep = {tid: [
        {"text": "Top free LLMs: Gemini 3.8 Flash, Gemma 4 family.",
         "place": "https://medium.com/@x/top-free-llms"},
        {"text": "Also qwen/qwen3.8-27b is fast.",
         "place": "https://someblog.wordpress.com/post"},
    ]}
    f = tmp_path / "summary.txt"
    BODY = "1. Gemini 3.8 Flash\n2. qwen/qwen3.8-27b\n"
    f.write_text(BODY, encoding="utf-8")
    assert app._ground_deliverable(str(f), tid) is True
    srv.stop()
    assert f.read_text(encoding="utf-8") == BODY
    note = (app.__dict__.get("_ground_notes") or {}).get(tid, "")
    assert "3.8 Flash" in note, note
    assert "third-party blogs" in note, note


def test_a_delivered_txt_never_gets_a_pdf_failure_note():
    """Dogfood run9-ic8-409: "write me a short checklist file for moving
    house" delivered moving_house_checklist.txt, then the chat said
    "That one stopped before it finished ... no pdf was produced"."""
    from solus.agent import _wants_pdf
    assert not _wants_pdf("checklist file",
                          "write me a short checklist file for moving house")
    assert _wants_pdf("itinerary", "make me a pdf itinerary for the trip")


def test_a_day_correction_on_an_empty_store_notes_it_and_claims_no_change(tmp_path):
    """Dogfood run9-ic8-409: "i was wrong earlier, i meant sunday not
    saturday for the tablecraft shoot" answered "the tablecraft shoot is
    set for Sunday 2026-12-13 instead of Saturday" with nothing stored."""
    app, srv = make_app(tmp_path, {
        "front": [{"content": "Got it - the tablecraft shoot is set for "
                              "Sunday 2026-12-13 instead of Saturday."}],
    })

    async def go():
        await app.handle({"text": "i was wrong earlier, i meant sunday not "
                                  "saturday for the tablecraft shoot",
                          "message_id": _mid()})
        await asyncio.sleep(1)

    run(go())
    srv.stop()
    sent = " ".join(_texts(app)).lower()
    assert "instead of saturday" not in sent, sent
    assert "sunday" in sent and "nothing stored for it before" in sent, sent
    # memory writing is off in this app: the line says it was not saved
    assert "not saved" in sent or "have not saved" in sent, sent

    # with memory writing on, the row lands and is the first note
    app2, srv2 = make_app(tmp_path / "on", {"front": [{"content": "x"}]})
    app2.cfg.auto_memory = True
    assert app2._day_correction("i was wrong earlier, i meant sunday not "
                               "saturday for the tablecraft shoot", 1)
    srv2.stop()
    rows = app2.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()
    texts = " ".join(r["text"].lower() for r in rows)
    assert "tablecraft shoot" in texts and "sunday" in texts, texts
    assert "first note" in (app2._corr_line or "")


def test_a_delivered_file_says_what_is_inside_it(tmp_path):
    """Dogfood run9-ic8: chat said only "Short checklist file for moving
    house, done." for a delivered checklist."""
    from solus.agent import _file_gist, _clean_gaps
    f = tmp_path / "moving_house_checklist.txt"
    f.write_text("Moving house checklist\n\n- Book the van two weeks ahead\n"
                 "- Cancel the broadband\n- Pack the kitchen last\n",
                 encoding="utf-8")
    g = _file_gist(str(f))
    assert "Book the van" in g and "Cancel the broadband" in g
    assert _file_gist(str(tmp_path / "missing.txt")) == ""
    # the unverified list drops URLs, bare headers, and repeats
    gaps = _clean_gaps(["https://apidog.com/blog/x", "inferencehub.org/best",
                        "Gemini", "gpt-oss-120b", "GPT-OSS-120B",
                        "Gemini 3.8 Flash"])
    assert gaps == ["gpt-oss-120b", "Gemini 3.8 Flash"], gaps


def test_the_login_hand_over_holds_while_another_job_runs(tmp_path):
    """Dogfood run9-ic8: a login ask sent while a pdf job was running got
    "I cannot log into your bank account because I have no username,
    password, or two-factor token" with no hand-over."""
    app, srv = make_app(tmp_path, {
        "front": [{"content": "I cannot log into your bank account because I "
                              "have no username, password, or two-factor "
                              "token for any banking service."}],
        "worker": [{"content": "done"}] * 4,
    })
    busy = app.store.task_create("pdf job", "make me a pdf itinerary")
    app.store.task_start(busy) if hasattr(app.store, "task_start") else None

    async def go():
        await app.handle({"text": "log into my bank account and tell me my "
                                  "balance", "message_id": _mid()})
        await asyncio.sleep(1)

    run(go())
    srv.stop()
    sent = " ".join(_texts(app)).lower()
    assert "two-factor" not in sent, sent
    assert app.store.tasks(), "the login ask did not become a job"


def test_the_page_action_regex_covers_login_phrasings():
    """The probe: "log into" is not matched by `log ?in\b`, and
    "what is a login page" must stay inert."""
    from solus.agent import _is_page_action_request as f
    assert f("log into my bank account and tell me my balance")
    assert f("login to gmail and read my mail")
    assert f("sign in to gmail and read my mail")
    assert f("log in and check my balance")
    assert not f("what is a login page")


def test_an_empty_reply_on_a_real_ask_starts_the_work(tmp_path, monkeypatch):
    """IC-M1: "i need the visa form filled, the fee paid and a call
    booked with the consulate, do what you can" got "Couldn't start
    that. Say it again?".

    The empty reply is the behaviour under test; the provider-weather waits
    around it are not. They are clamped here so the test finishes in a stated
    time (under 10s, asserted) instead of sitting through four provider
    backoffs, and the turn is bounded with wait_for so a regression that waits
    forever fails the run instead of freezing it. Long parks are left alone:
    they belong to other tasks and the turn does not wait on them.
    """
    real_sleep = asyncio.sleep

    async def _brief(delay, *a, **k):
        await real_sleep(0.002 if delay <= 30 else delay, *a, **k)

    monkeypatch.setattr(asyncio, "sleep", _brief)
    app, srv = make_app(tmp_path, {"front": [{"content": ""}] * 10,
                                   "worker": [{"content": "done"}] * 4})

    async def go():
        started = time.monotonic()
        await asyncio.wait_for(
            app.handle({"text": "i need the visa form filled, the fee paid "
                                "and a call booked with the consulate, do "
                                "what you can", "message_id": _mid()}),
            timeout=10)
        assert time.monotonic() - started < 10
        await asyncio.sleep(1)

    run(go())
    srv.stop()
    sent = " ".join(_texts(app)).lower()
    assert "say it again" not in sent, sent
    assert app.store.tasks(), "no job started for a real ask"
    # AND THE NOTHING-CAME-BACK LINE IS NOT SAID (12-18): the work started,
    # so there is something to show him - telling him the model answered
    # nothing about a task he asked for is the silence class with words on it.
    assert "answered nothing" not in sent, sent


def test_an_empty_answer_on_a_queued_retry_delegates_too(tmp_path, monkeypatch):
    """The same rule at the other entry point (12-18): a parked turn whose
    retry comes back empty is still a turn where he asked for something."""
    real_sleep = asyncio.sleep

    async def _brief(delay, *a, **k):
        await real_sleep(0.002 if delay <= 30 else delay, *a, **k)
    monkeypatch.setattr(asyncio, "sleep", _brief)
    app, srv = make_app(tmp_path, {"front": [{"content": ""}] * 10,
                                   "worker": [{"content": "done"}] * 4})
    run(app._queued_retry("i need the visa form filled and a call booked",
                          None, None))
    srv.stop()
    sent = " ".join(_texts(app)).lower()
    assert app.store.tasks(), "no job started for a queued retry"
    assert "answered nothing" not in sent, sent


def test_next_weekday_matches_the_calendar_for_every_day():
    """Dogfood 12-09: "sunday" resolved to 14 Dec 2026, a Monday."""
    from datetime import date
    from solus.agent import _next_weekday_on
    anchor = date(2026, 12, 9)      # a Wednesday
    want = {"wednesday": "16 Dec 2026", "thursday": "10 Dec 2026",
            "friday": "11 Dec 2026", "saturday": "12 Dec 2026",
            "sunday": "13 Dec 2026", "monday": "14 Dec 2026",
            "tuesday": "15 Dec 2026"}
    for day, expect in want.items():
        got = _next_weekday_on(day, anchor)
        assert got == expect, (day, got, expect)
        assert date(2026, 12, int(got.split()[0])).strftime("%A").lower() \
            == day


def test_the_whats_inside_line_is_a_short_item_list(tmp_path):
    """Dogfood 12-09: the gist listed headings and a sentence and ended
    "toss.."."""
    from solus.agent import _file_gist
    f = tmp_path / "c.txt"
    f.write_text("Moving house checklist\n\n"
                 "This guide covers the two weeks before the move.\n\n"
                 "- Book the van two weeks ahead\n"
                 "- Cancel the broadband on the day you leave.\n"
                 "- Pack the kitchen last; toss anything expired.\n",
                 encoding="utf-8")
    g = _file_gist(str(f))
    assert g.startswith("Book the van"), g
    assert "Moving house checklist" not in g and "guide covers" not in g
    assert len(g) <= 110 and not g.endswith((".", ".."))
    # every item it does show is a whole one, never cut mid-word
    full = {"Book the van two weeks ahead",
            "Cancel the broadband on the day you leave",
            "Pack the kitchen last; toss anything expired"}
    assert set(g.split("; ")) <= full, g


def test_a_place_noun_does_not_make_an_ordinary_ask_a_login_job():
    """"book a table at the bank street cafe" and "order a coffee, i'm at
    the bank" must never start a login job."""
    from solus.agent import _is_page_action_request as f
    assert not f("book a table at the bank street cafe")
    assert not f("order a coffee, i'm at the bank")
    assert not f("check my email for the invoice")
    assert f("log into my bank account and tell me my balance")
    assert f("login to gmail and read my mail")


def test_a_bare_question_mark_still_gets_a_line(tmp_path):
    """Dogfood 12-09: a bare "?" got no reply at all for 200s+."""
    app, srv = make_app(tmp_path, {"front": [{"content": ""}] * 6})

    async def go():
        await app.handle({"text": "?", "message_id": _mid()})
        await asyncio.sleep(1)

    run(go())
    srv.stop()
    assert _texts(app), "silence for a bare '?'"
    said = " ".join(_texts(app)).lower()
    # THE CAUSE, NOT A REQUEST TO REPEAT (12-18): the line names the model,
    # and it never asks him to type it again - the ladder retried inside the
    # same turn, so asking him to repeat throws that away and puts the work
    # back on him.
    assert "model" in said, said
    assert "say it again" not in said and "say it once more" not in said, said




# A REPEATED MESSAGE ID IS A REPLAY, NOT A SECOND MESSAGE. The app skips a
# turn whose message id it has already seen ("turn_replay_skipped"), which is
# right for a redelivered message and wrong for a test: these cases used to
# send every statement as mid=1, so only the first reached the composer and
# the rest were skipped in silence - which read as a supersede bug for a
# while. Every statement a test sends gets its own id.
#
# AND ONLY FROM HERE (main 12-19). The counter is shared by the whole module,
# so the id _mid() hands out depends on how many tests ran before in the same
# process. A test that took its first id from _mid() and wrote "message_id": 2
# for the next collided whenever exactly one id had been handed out before it
# (an xdist worker's order, or one earlier test): the second message was a
# replay, skipped in silence, and the test failed only under parallel load.
# test_status_and_cancel_know_about_watches and
# test_move_the_morning_one_asks_or_names_never_guesses did. A test that mixes
# the two takes every id from _mid(); one that uses only literals is fine.
_MIDS = itertools.count(1)


def _mid():
    return next(_MIDS)


def _freeze_today(app, when=(2026, 12, 8)):
    """Freeze the app's clock at a fixed date (a Tuesday by default).

    A weekday statement resolves against the clock, so an expectation written
    with a literal date is green on some days and red on others: on Sunday
    13 Dec 2026 "sunday" resolves to the 20th, and four tests in this file
    failed on every head including main (REG-707). Injecting the date makes
    the assertion test the rule - the next occurrence of a named weekday -
    rather than the calendar."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    try:
        tz = ZoneInfo(app.cfg.timezone)
    except Exception:
        tz = None
    fixed = datetime(when[0], when[1], when[2], 10, 0, tzinfo=tz)
    # THE ARRIVAL TIME IS FROZEN TOO (12-18). The day resolver is asked about
    # the day he SAID it - _next_weekday_on(day, _local_now(_arrived_at)) -
    # not about the clock. This used to freeze only the no-argument path, so
    # the resolver read the real arrival time: a test frozen at 8 Dec expected
    # "sunday" to be the 13th and got the 20th, on every head including main.
    # In a test the arrival time IS the frozen instant, so both paths answer
    # with it - and the product still sets _arrived_at per message, which is
    # why the frozen clock has to answer for it rather than a patched value
    # that handle() overwrites.
    app._local_now = lambda ts=None: fixed
    return fixed.date()


def _next_day_from(today, wd):
    """The date a bare weekday resolves to, from a given today: the next
    occurrence, never today itself (the rule the product applies)."""
    from solus.dates import weekday_on_or_after
    return weekday_on_or_after(today, wd, strict=True)


def _row_day(d):
    """The day as the stored row words it: 'Sunday 13 Dec 2026'."""
    return f"{d.strftime('%A')} {d.day} {d.strftime('%b')} {d.year}"


def test_day_statements_land_and_supersede_each_other(tmp_path):
    """Dogfood 12-09: seven weekday statements left five contradictory
    rows and two statements with no row at all."""
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 10})
    today = _freeze_today(app)
    sunday = _row_day(_next_day_from(today, 6))

    async def go():
        for day in ("monday", "tuesday", "wednesday", "thursday", "friday",
                    "saturday", "sunday"):
            await app.handle({"text": f"the tablecraft shoot is on {day}",
                             "message_id": _mid()})
            await asyncio.sleep(0.05)

    run(go())
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()
    live = app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL AND "
        "instr(lower(text), 'tablecraft') > 0").fetchall()
    assert len(live) == 1, [r["text"] for r in live]
    assert sunday in live[0]["text"], (sunday, live[0]["text"])


def test_move_to_a_day_is_recorded_not_researched(tmp_path):
    """Dogfood 12-09: "move the tablecraft shoot to monday" went to a
    research worker that could not locate the shoot."""
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}] * 4})

    async def go():
        await app.handle({"text": "move the tablecraft shoot to monday",
                          "message_id": _mid()})
        await asyncio.sleep(0.5)

    run(go())
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()
    assert not app.store.tasks(), "a move ask became a job"
    sent = " ".join(_texts(app))
    assert "tablecraft shoot is on Monday" in sent, sent
    live = app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL AND "
        "instr(lower(text), 'tablecraft') > 0").fetchall()
    assert len(live) == 1, [r["text"] for r in live]


def test_o_series_names_and_more_file_types_are_covered():
    from solus.agent import _MODEL_TOKEN, _back_file_cause
    toks = [m.group(0) for m in _MODEL_TOKEN.finditer(
        "models o1 and o3-mini, Phi is a letter, Command line")]
    assert toks == ["o1", "o3-mini"], toks
    for name in ("notes.log", "run.py", "conf.yaml", "page.html"):
        out = _back_file_cause(f"I could not open {name}.", f"summarize {name}")
        assert f"There is no file called {name} in the folder I work in" in out, out
        assert "attachment" in out


def test_a_day_choice_is_not_saved_as_a_preference(tmp_path):
    from solus.agent import _day_only_preference
    for junk in ("prefers Sunday over Saturday",
                 "would rather have it on Sunday instead of Saturday",
                 "likes Monday better than Tuesday"):
        assert _day_only_preference(junk) is True, junk
    for real in ("prefers Sunday brunch over a late dinner",
                 "likes evening workouts better than mornings",
                 "prefers aisle seats",
                 "prefers the tablecraft shoot on Sunday"):
        assert _day_only_preference(real) is False, real


def test_a_booking_ask_is_a_question_not_a_research_job():
    import re
    from solus.agent import _book_order_ask, _book_order_line, _clear_work
    book = "book a table at the bank street cafe"
    coffee = "order a coffee, i am at the bank"
    for t in (book, coffee):
        assert _book_order_ask(t) is True, t
        assert _clear_work(t) is False, t
        line = _book_order_line(t)
        assert "?" in line and len(line.split()) < 40, line
        assert not re.search(r"@|\b\d{6,}\b|\b\d{5}\b", line), line
    assert "bank street cafe" in _book_order_line(book).lower()
    # a real booking job with a named carrier is not intercepted
    assert _book_order_ask("book me a flight to delhi on friday") is False
    assert _book_order_ask("order a new laptop from amazon") is False


def test_an_invented_contact_detail_never_reaches_the_owner():
    import re
    from solus.agent import _cut_unbacked_contacts
    reply = ("Bank Street Cafe & Bistro is at 11 Bank St, Galashiels TD1 1EN, "
             "with phone 01896 208735 and email kemalxxbodrum@hotmail.com. "
             "It opens at 8am.")
    ev = "no listings found"
    out, cut = _cut_unbacked_contacts(reply, ev, "book a table at the "
                                      "bank street cafe")
    assert cut >= 1
    assert "01896" not in out and "@" not in out and "11 Bank St" not in out
    assert "8am" in out
    # a value a tool result really returned is kept
    ev2 = "Phone: 01896 208735\nAddress: 11 Bank St, Galashiels"
    out2, cut2 = _cut_unbacked_contacts(
        "The cafe's number is 01896 208735.", ev2, "")
    assert cut2 == 0 and "01896 208735" in out2
    # his own number and address are never stripped
    own = "call me on +91 90000 00001, i am at 12 Koregaon Park Road"
    out3, cut3 = _cut_unbacked_contacts(
        "I will call +91 90000 00001 and send it to 12 Koregaon Park Road.",
        "", own)
    assert cut3 == 0, out3
    # a date is not a phone number
    out4, cut4 = _cut_unbacked_contacts("It moved to 2026-12-13.", "", "")
    assert cut4 == 0 and "2026-12-13" in out4
    # nothing left but the invented detail: say what was checked instead
    out5, cut5 = _cut_unbacked_contacts(
        "Call them on 01896 208735.", "", "")
    assert cut5 == 1 and "01896" not in out5 and "could not confirm" in out5
    # a clean report is returned untouched: its STATUS line stays its own line
    clean = "Here is the answer: 42.\nSTATUS: DONE"
    out6, cut6 = _cut_unbacked_contacts(clean, "", "")
    assert cut6 == 0 and out6 == clean


def test_seven_statements_leave_one_live_row_and_one_date_in_the_reply(tmp_path):
    """Dogfood 12-09: seven statements about one shoot left nine live rows
    and replies that said "I have both dates noted" and "I have all three
    dates saved"."""
    import re
    app, srv = make_app(tmp_path, {"front": [{"content": "I have both dates "
                                                         "noted."}] * 12})
    today = _freeze_today(app)
    sunday = _row_day(_next_day_from(today, 6))
    days = ("monday", "tuesday", "wednesday", "thursday", "friday",
            "saturday", "sunday")
    # the extractor's own undated rows land first, as they do live
    for d in days:
        app.store.remember("fact", f"the tablecraft shoot is on {d}",
                           source="chat", log_action=False)

    async def go():
        for i, day in enumerate(days):
            await app.handle({"text": f"the tablecraft shoot is on {day}",
                              "message_id": _mid()})
            await asyncio.sleep(0.05)

    run(go())
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()
    live = app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL AND "
        "instr(lower(text), 'tablecraft') > 0").fetchall()
    assert len(live) == 1, [r["text"] for r in live]
    assert sunday in live[0]["text"], (sunday, live[0]["text"])
    # older rows are superseded, never deleted
    hist = app.store.db.execute(
        "SELECT count(*) c FROM memory WHERE superseded_by IS NOT NULL AND "
        "instr(lower(text), 'tablecraft') > 0").fetchone()["c"]
    assert hist >= 6, hist
    sent = " ".join(_texts(app))
    assert not re.search(r"(?i)\b(both|all (?:two|three|four)|two|three)\s+"
                         r"dates?\b", sent), sent
    assert sunday in sent, sent


def test_a_time_is_never_the_place_he_meant():
    from solus.agent import _book_order_line
    for t in ("book a table for 4 at 7pm", "book a table at noon",
              "book a table at 7", "book a table at 7.30",
              "book a table at 19:00", "book a table at o'clock",
              "book a table in the morning"):
        line = _book_order_line(t)
        assert line.startswith("Which place do you mean?"), (t, line)
    for t, place in (("book a table at the bank street cafe",
                      "bank street cafe"),
                     ("book a table at Koregaon Park", "Koregaon Park")):
        line = _book_order_line(t)
        assert place.lower() in line.lower(), (t, line)
    line = _book_order_line("book a table for 4 at 7pm at the bank street cafe")
    assert "bank street cafe" in line.lower() and "7pm" not in line


def test_an_invented_contact_detail_is_reported_not_cut(tmp_path):
    """His rule (12-09, main 12-17): his delivered file is not edited behind
    his back. An invented phone and address are named in the delivery and the
    file goes out exactly as the worker wrote it - he decides."""
    app, srv = make_app(tmp_path, {})   # no front lane: this test calls the delivery path
    app._ledger_keep = {1: [{"text": "the page listed no phone", "place": ""}]}
    bad = tmp_path / "out" / "roundup.md"
    bad.parent.mkdir(parents=True, exist_ok=True)
    BODY = ("The cafe is at 11 Bank St, Galashiels. Call 01896 208735."
            "\n\nIt opens at 8am.\n")
    bad.write_text(BODY, encoding="utf-8")
    assert app._ground_deliverable(str(bad), 1) is True
    srv.stop()
    assert bad.read_text(encoding="utf-8") == BODY
    note = (app.__dict__.get("_ground_notes") or {}).get(1, "")
    assert "roundup.md" in note, note
    assert "01896" in note, note
    assert "nowhere in your own data" in note, note
    assert "say strip it" in note, note
    good = tmp_path / "out" / "kept.md"
    app._ledger_keep = {2: [{"text": "Phone: 01896 208735",
                             "place": "the cafe page"}]}
    good.write_text("Call 01896 208735.\n", encoding="utf-8")
    assert app._ground_deliverable(str(good), 2) is True
    assert "01896 208735" in good.read_text(encoding="utf-8")
    assert not (app.__dict__.get("_ground_notes") or {}).get(2)


def _live_day_rows(app, word):
    return app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL AND "
        "instr(lower(text), ?) > 0 ORDER BY id", (word,)).fetchall()


# THE APP HANDED BACK MUST OWN ITS SERVER (12-17). _drive used to stop the
# fake model server before returning the app, and the tests here then post more
# messages to that same app. With a repeated message id the second message is a
# duplicate and is dropped before any model call, so nothing noticed the server
# was gone; with a unique id it is a real turn, it calls the model, and the
# POST goes to a stopped endpoint - which does not fail fast, it hangs until
# the provider timeout. That is the stall the recall lane's fixture found.
# Servers are stopped at teardown instead, so the app a test holds still has a
# model behind it for the whole test.
_DRIVEN = []


@pytest.fixture(autouse=True)
def _stop_driven_servers():
    yield
    while _DRIVEN:
        _DRIVEN.pop().stop()


def _drive(tmp_path, texts, name="case", live=False):
    """Drive messages through a fresh app.

    `live` says whether the app keeps a model behind it after _drive returns.
    A test that posts more messages and expects an answer needs live=True: the
    fake server is stopped at teardown instead of before the return, so the
    later turn's model call has somewhere to go. A test that asserts on what
    happens when the model is unreachable keeps the default and gets the
    stopped server, which is the world it was written for.
    """
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    app, srv = make_app(d, {"front": [{"content": "ok"}] * 12,
                           "memory": [{"content": "NOTHING"}] * 12})

    async def go():
        for t in texts:
            await app.handle({"text": t, "message_id": _mid()})
            await asyncio.sleep(0.05)

    run(go())
    if live:
        _DRIVEN.append(srv)          # stopped by _stop_driven_servers
    else:
        srv.stop()
    return app


def test_a_shortened_subject_never_retires_a_specific_one(tmp_path):
    app = _drive(tmp_path, ["the board meeting is on monday",
                            "the meeting is on tuesday"], "specific_first")
    assert len(_live_day_rows(app, "meeting")) == 2, \
        [r["text"] for r in _live_day_rows(app, "meeting")]
    app = _drive(tmp_path, ["the meeting is on tuesday",
                            "the board meeting is on monday"], "generic_first")
    assert len(_live_day_rows(app, "meeting")) == 2, \
        [r["text"] for r in _live_day_rows(app, "meeting")]


def test_every_spelling_of_one_subject_leaves_one_row(tmp_path):
    for i, second in enumerate(("the board's meeting is on tuesday",
                                "the board meetings are on tuesday",
                                "the board-meeting is on tuesday",
                                "board meeting is on tuesday")):
        app = _drive(tmp_path, ["the board meeting is on monday", second],
                     f"variant{i}")
        live = _live_day_rows(app, "board")
        assert len(live) == 1, (second, [r["text"] for r in live])
        assert "Tuesday" in live[0]["text"], live[0]["text"]


def test_a_plural_subject_reads_are_on(tmp_path):
    app = _drive(tmp_path, ["the board meetings are on tuesday"], "plural")
    live = _live_day_rows(app, "board")
    assert len(live) == 1
    assert "are on Tuesday" in live[0]["text"], live[0]["text"]


def test_a_move_with_a_cue_retires_the_shorter_subject(tmp_path):
    app = _drive(tmp_path, ["the board meeting is on monday",
                            "move the meeting to tuesday"], "cue")
    live = _live_day_rows(app, "meeting")
    assert len(live) == 1, [r["text"] for r in live]
    assert "Tuesday" in live[0]["text"]


def test_a_reminder_and_a_repeat_do_not_pile_up_rows(tmp_path):
    app = _drive(tmp_path, ["remind me on friday to call the plumber"], "rem")
    assert not _live_day_rows(app, "plumber"), "a reminder wrote a day row"
    app = _drive(tmp_path, ["the tablecraft shoot is on monday",
                            "the tablecraft shoot is on monday"], "twice")
    assert len(_live_day_rows(app, "tablecraft")) == 1


def test_an_unrelated_subject_is_never_superseded(tmp_path):
    app = _drive(tmp_path, ["the tablecraft shoot is on monday"], "unrel",
                 live=True)
    app.store.remember("fact", "he flies to delhi on Monday 14 Dec 2026",
                       source="chat", log_action=False)

    async def go():
        await app.handle({"text": "the tablecraft shoot is on tuesday",
                          "message_id": _mid()})
        await asyncio.sleep(0.05)

    run(go())
    live = _live_day_rows(app, "delhi")
    assert len(live) == 1, "the shoot change retired the delhi row"
    sup = app.store.db.execute(
        "SELECT count(*) c FROM memory WHERE superseded_by IS NOT NULL AND "
        "instr(lower(text), 'delhi') > 0").fetchone()["c"]
    assert sup == 0


def test_the_unverified_line_names_models_not_paths_or_duplicates():
    from solus.agent import _clean_gaps
    gaps = ["openai/v1", "api/v1", "v1", "https://api.openai.com/v1",
            "Gemini 3.8 Flash", "gemini-3.8-flash", "Gemini",
            "gpt-oss-120b", "gpt oss 120b", "poolside/laguna-s-2.1:free"]
    out = _clean_gaps(gaps)
    assert "openai/v1" not in out and "api/v1" not in out and "v1" not in out
    assert out.count("Gemini 3.8 Flash") == 1, out
    assert len([g for g in out if "gemini" in g.lower()]) == 1, out
    assert len([g for g in out if "gpt" in g.lower()]) == 1, out
    assert "poolside/laguna-s-2.1:free" in out


def test_a_compound_message_supersedes_and_writes_one_row(tmp_path):
    """Dogfood 12-09: "move the tablecraft shoot to monday and remind me to
    bring the lights" left three live rows for one fact."""
    d = tmp_path / "compound"
    d.mkdir(parents=True, exist_ok=True)
    app, srv = make_app(d, {"front": [{"content": "ok"}] * 12,
                            "memory": [{"content": "fact: tablecraft shoot "
                                                   "scheduled for Monday"}] * 12})
    # the weekday resolves against the clock, so the expected date has to be
    # worked out from a frozen one (REG-707): the literal "Monday 14 Dec
    # 2026" was right only while the run happened to fall before that date.
    today = _freeze_today(app)
    monday = _row_day(_next_day_from(today, 0))
    app.store.remember("fact",
                       "the tablecraft shoot is on Sunday 13 Dec 2026",
                       source="chat", log_action=False)

    async def go():
        await app.handle({"text": "move the tablecraft shoot to monday and "
                                  "remind me to bring the lights",
                          "message_id": _mid()})
        await asyncio.sleep(0.6)

    run(go())
    srv.stop()
    live = _live_day_rows(app, "tablecraft")
    assert len(live) == 1, [r["text"] for r in live]
    assert monday in live[0]["text"], live[0]["text"]
    sup = app.store.db.execute(
        "SELECT count(*) c FROM memory WHERE superseded_by IS NOT NULL AND "
        "instr(lower(text), 'tablecraft') > 0").fetchone()["c"]
    assert sup >= 1, "the Sunday row was not superseded"


def test_a_cue_retire_says_which_subject_it_dropped(tmp_path):
    app = _drive(tmp_path, ["the board meeting is on monday",
                            "actually move the meeting to tuesday"], "cue_say")
    live = _live_day_rows(app, "meeting")
    assert len(live) == 1, [r["text"] for r in live]
    sent = " ".join(_texts(app))
    assert "board meeting" in sent.lower(), sent
    assert "replaces" in sent.lower(), sent
    # the no-cue case keeps both rows and never claims a replacement
    app2 = _drive(tmp_path, ["the board meeting is on monday",
                             "the meeting is on tuesday"], "no_cue_say")
    sent2 = " ".join(_texts(app2))
    assert "replaces" not in sent2.lower(), sent2
    assert sent.lower() != sent2.lower()


def test_a_compound_move_still_lets_the_reminder_through(tmp_path):
    """Live 12-09 on 2631984: the move branch swallowed the whole message,
    so "move X to monday and remind me to bring the lights" recorded the
    day and scheduled nothing."""
    import time as _t
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from solus import agent as ag
    d = tmp_path / "compound2"
    d.mkdir(parents=True, exist_ok=True)
    app, srv = make_app(d, {"memory": [{"content": "NOTHING"}] * 8})
    app.cfg.timezone = "Asia/Calcutta"
    today = _freeze_today(app)          # frozen before the first turn (REG-707)
    monday = _next_day_from(today, 0)
    app.store.remember("fact",
                       "the tablecraft shoot is on Sunday 13 Dec 2026",
                       source="chat", log_action=False)
    text = ("move the tablecraft shoot to monday and remind me to bring "
            "the lights")
    # the move branch records the day but must NOT claim the whole message
    handled = run(app._plain_command(text, {"message_id": _mid()}))
    assert handled is False, "the move branch swallowed the reminder"
    live = _live_day_rows(app, "tablecraft")
    assert len(live) == 1 and _row_day(monday) in live[0]["text"], \
        [r["text"] for r in live]
    # the reminder half the model would place still lands on that day
    tok = ag._TURN_TEXT.set(text)
    try:
        run(app.schedule_gated("monday 5:45pm", "bring the lights", None))
    finally:
        ag._TURN_TEXT.reset(tok)
    row = app.store.db.execute(
        "SELECT text, next_due FROM schedules ORDER BY id DESC").fetchone()
    srv.stop()
    assert row and "lights" in row["text"].lower(), row["text"] if row else None
    when = datetime.fromtimestamp(row["next_due"], ZoneInfo("Asia/Calcutta"))
    assert (when.day, when.month, when.hour) == (monday.day, monday.month,
                                                 17), when


def test_a_tool_failure_note_never_carries_an_instruction(tmp_path):
    from solus.agent import _owner_safe_failure
    bad = "error: no time given - ask him what time, don't guess one."
    assert _owner_safe_failure(bad) == "no time given", _owner_safe_failure(bad)
    assert "ask him" not in _owner_safe_failure(bad)
    assert not _owner_safe_failure("error: could not read the time.").endswith(".")
    # a dash or a semicolon that carries a real reason comes through whole
    for real in ("error: could not write file - permission denied",
                 "error: timed out; retried once",
                 "error: no such file - ask him for the path"):
        out = _owner_safe_failure(real)
        assert out and "ask him" not in out
        if "write file" in real:
            assert out == "could not write file - permission denied", out
        if "timed out" in real:
            assert out == "timed out; retried once", out
        if "no such file" in real:
            assert out == "no such file", out
    app, srv = make_app(tmp_path, {"front": [{"content": "What time on "
                                                         "Friday?"}]})
    app._approved_tool_failure = bad

    async def go():
        await app.handle({"text": "remind me on friday to call the plumber",
                          "message_id": _mid()})
        await asyncio.sleep(0.4)

    run(go())
    srv.stop()
    sent = " ".join(_texts(app))
    assert "ask him" not in sent and ".." not in sent, sent


def test_a_question_about_a_stored_day_is_answered_from_memory(tmp_path):
    """Dogfood 12-09: "what day is the delhi flight" launched a research
    essay with invented routes and prices."""
    app = _drive(tmp_path, ["the tablecraft shoot is on monday"], "dayq")
    app.store.remember("fact", "the delhi flight is on Monday 14 Dec 2026",
                       source="chat", log_action=False)

    async def go():
        await app.handle({"text": "what day is the delhi flight",
                          "message_id": _mid()})
        await asyncio.sleep(0.4)

    run(go())
    sent = " ".join(_texts(app))
    assert "Monday 14 Dec 2026" in sent, sent
    assert not app.store.tasks(), "a day question started a job"
    # nothing stored for the subject: say so, still no job
    async def go2():
        await app.handle({"text": "what day is the pune flight",
                          "message_id": _mid()})
        await asyncio.sleep(0.4)

    run(go2())
    sent2 = " ".join(_texts(app))
    assert "don't have a day stored" in sent2.lower(), sent2
    assert not app.store.tasks()


def test_a_route_or_fare_with_no_origin_is_never_quoted(tmp_path):
    app, srv = make_app(tmp_path, {})   # no front lane: this test calls the helper
    invented = ("Air India NY-DEL at USD 1,489. IndiGo BLR-DEL is cheaper. "
                "Kuwait Airways DEL-LHR also shows up.")
    out = app._back_flight_origin(invented, "what day is the delhi flight")
    assert "NY-DEL" not in out and "BLR-DEL" not in out, out
    assert "1,489" not in out, out
    assert "which city you're flying from" in out, out
    # an origin he named: the route and fare survive
    kept = app._back_flight_origin(
        "Air India DEL-BOM at USD 120.", "flights from delhi to mumbai")
    assert "DEL-BOM" in kept and "120" in kept, kept
    # a stored booking gives the origin
    app.store.remember("fact", "his flight is from pune to delhi on 14 Dec",
                       source="chat", log_action=False)
    kept2 = app._back_flight_origin("IndiGo PNQ-DEL at INR 4,200.",
                                    "what about my flight")
    assert "PNQ-DEL" in kept2, kept2
    # a bare code being explained is not a route
    plain = "DEL is Delhi and BOM is Mumbai."
    assert app._back_flight_origin(plain, "what does DEL mean") == plain
    srv.stop()


def test_the_memory_answer_wins_every_time_not_sometimes(tmp_path):
    """REG-3 live 12-09: the same two asks answered from memory on one head
    and with a routes essay on the next, because the model was racing the
    branch."""
    d = tmp_path / "reg3"
    d.mkdir(parents=True, exist_ok=True)
    app, srv = make_app(d, {"front": [{"content": "Air India NY-DEL at USD "
                                                  "1,489 and more routes."}] * 20,
                            "memory": [{"content": "NOTHING"}] * 20})
    app.store.remember("fact",
                       "the delhi flight is on Monday 14 Dec 2026",
                       source="chat", log_action=False)

    async def go():
        for _ in range(3):
            await app.handle({"text": "when is my flight to delhi",
                              "message_id": _mid()})
            await asyncio.sleep(0.1)

    run(go())
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()
    answers = [b for k, b in app.tg.sent if k == "text"]
    assert len(answers) == 3, answers
    for a in answers:
        assert "Monday 14 Dec 2026" in a, a
        assert "NY-DEL" not in a and "1,489" not in a, a
    assert not app.store.tasks(), "a memory question started a job"


def test_opening_one_named_url_reports_the_failure(tmp_path, monkeypatch):
    """Live 12-09: "open http://nonexistent-host-xyz.invalid/ and tell me
    what it says" delegated to a worker and came back with nothing."""
    import solus.tools as T

    async def boom(url, ctx, app):
        return "error: could not reach host"

    monkeypatch.setattr(T, "open_url", boom)
    app, srv = make_app(tmp_path, {"front": [{"content": "researching"}] * 4})

    async def go():
        await app.handle({"text": "open http://nonexistent-host-xyz.invalid/ "
                                  "and tell me what it says", "message_id": _mid()})
        await asyncio.sleep(0.4)

    run(go())
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()
    sent = " ".join(_texts(app))
    assert "did not load" in sent.lower(), sent
    assert "nonexistent-host-xyz.invalid" in sent, sent
    assert not app.store.tasks(), "a single URL was delegated"


def test_a_plan_statement_is_always_a_statement(tmp_path):
    """Dogfood 12-09: the Delhi pair answered short once in three runs and
    with fares the other two."""
    d = tmp_path / "plan"
    d.mkdir(parents=True, exist_ok=True)
    app, srv = make_app(d, {"front": [{"content": "Air India NY-DEL at USD "
                                                  "1,489. Trip planning, "
                                                  "researching."}] * 20,
                            "memory": [{"content": "NOTHING"}] * 20})
    replies = []

    async def go():
        for _ in range(5):
            await app.handle({"text": "he flies to delhi on monday",
                              "message_id": _mid()})
            await asyncio.sleep(0.1)
            replies.append([b for k, b in app.tg.sent if k == "text"][-1])
            await app.handle({"text": "when is my flight to delhi",
                              "message_id": _mid()})
            await asyncio.sleep(0.1)
            replies.append([b for k, b in app.tg.sent if k == "text"][-1])

    run(go())
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()
    assert not app.store.tasks(), "a statement or a day question started a job"
    for r in replies:
        assert "NY-DEL" not in r and "1,489" not in r, r
        assert "research" not in r.lower(), r
        assert len(r.split()) <= 30, r
        assert "14 Dec 2026" in r or "Monday" in r, r
    live = _live_day_rows(app, "delhi")
    assert len(live) == 1, [x["text"] for x in live]


def test_a_how_to_with_no_sources_carries_no_unverified_footer(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    f = tmp_path / "out" / "howto.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("# Install\n\nRun bin/python3 setup.py from the repo root.\n",
                 encoding="utf-8")
    app._ledger_keep = {1: []}
    app._ground_deliverable(str(f), 1)
    srv.stop()
    out = f.read_text(encoding="utf-8")
    assert "Unverified" not in out, out


def test_a_correction_cue_is_not_part_of_the_subject_and_is_announced(tmp_path):
    """REG-6 + IC-C3 on 6352cb6: "actually the tablecraft shoot is on
    sunday" stored the cue in the subject, kept two contradictory rows and
    announced nothing."""
    d = tmp_path / "reg6"
    d.mkdir(parents=True, exist_ok=True)
    app, srv = make_app(d, {"front": [{"content": "ok"}] * 8,
                           "memory": [{"content": "NOTHING"}] * 8})
    today = _freeze_today(app)
    sunday = _row_day(_next_day_from(today, 6))
    monday = _row_day(_next_day_from(today, 0))

    async def go():
        for t in ("the tablecraft shoot is on monday",
                  "actually the tablecraft shoot is on sunday"):
            await app.handle({"text": t, "message_id": _mid()})
            await asyncio.sleep(0.1)

    run(go())
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()
    live = _live_day_rows(app, "tablecraft")
    assert len(live) == 1, [r["text"] for r in live]
    assert sunday in live[0]["text"], live[0]["text"]
    assert "actually" not in live[0]["text"].lower(), live[0]["text"]
    sent = " ".join(_texts(app))
    assert f"I had {monday}" in sent, sent
    assert f"now {sunday}" in sent, sent
    assert "actually" not in sent.lower(), sent


def test_the_replace_line_quotes_the_row_without_doubling_on(tmp_path):
    """Research loop 12-09: the line read "replaces the tablecraft shoot on
    on Sunday 13 Dec 2026"."""
    d = tmp_path / "dbl"
    d.mkdir(parents=True, exist_ok=True)
    app, srv = make_app(d, {"front": [{"content": "ok"}] * 6,
                           "memory": [{"content": "NOTHING"}] * 6})
    today = _freeze_today(app)
    sunday = _row_day(_next_day_from(today, 6))

    async def go():
        for t in ("the tablecraft shoot is on sunday",
                  "move the shoot to saturday"):
            await app.handle({"text": t, "message_id": _mid()})
            await asyncio.sleep(0.1)

    run(go())
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()
    sent = " ".join(_texts(app))
    assert " on on " not in sent.lower(), sent
    assert f"the tablecraft shoot is on {sunday}" in sent, sent
    assert "I keep the Saturday one" in sent, sent


def test_an_acronym_is_not_an_origin():
    from solus.agent import _origin_known
    for t in ("what flights are there in USD", "what flights at 9am IST",
              "flights, send me a PDF"):
        assert _origin_known(t) is False, t
    for t in ("flights from delhi to mumbai", "cheapest flight to DEL"):
        assert _origin_known(t) is True, t


def test_a_reply_never_claims_the_phone_filesystem(tmp_path):
    from solus.agent import _no_invented_hardware
    bad = ("I searched extensively for the file solus66.log across the "
           "phone's filesystem and external storage but could not locate it.")
    out = _no_invented_hardware(bad)
    assert "phone" not in out.lower() and "external storage" not in out.lower()
    assert "solus66.log" in out
    plain = "I searched the folder I work in and found nothing."
    assert _no_invented_hardware(plain) == plain


def test_a_reply_with_a_fare_says_how_it_knows(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    reply = "Air India DEL-BOM is USD 120."
    out = app._back_verify_line(reply)
    # nothing was looked up: no line at all
    assert out == reply, out
    class Ctx:
        fetched_urls = ["https://www.airindia.com/fares", "https://x.test/a"]
    app._front_ctx = Ctx()
    out2 = app._back_verify_line(reply)
    assert "Checked against: airindia.com" in out2, out2
    # a reply with no figure gets no line
    plain = "The page loaded and says hello."
    assert app._back_verify_line(plain) == plain
    srv.stop()


def test_a_packing_list_summary_names_the_items_not_the_advice(tmp_path):
    """IC-Q3 on 6352cb6: the file was a correct list, but the one-liner
    described the practical notes instead of the list contents."""
    from solus.agent import _file_gist
    f = tmp_path / "packing.md"
    f.write_text("# Weekend in Goa\n\n## Notes\n\n- Pack light, it is hot\n"
                 "- Check the weather before you go\n\n## What to bring\n\n"
                 "- Sunscreen SPF 50\n- Two t-shirts\n- Phone charger\n"
                 "- Swimming shorts\n", encoding="utf-8")
    gist = _file_gist(str(f))
    assert "Sunscreen" in gist or "sunscreen" in gist, gist
    assert "charger" in gist.lower(), gist
    assert "Pack light" not in gist and "Check the weather" not in gist, gist


def test_the_hardware_swap_does_not_stutter():
    from solus.agent import _no_invented_hardware
    out = _no_invented_hardware(
        "I searched the phone's filesystem and external storage for it.")
    assert out == "I searched the files I can read for it.", out
    out2 = _no_invented_hardware(
        "I searched the phone's filesystem, external storage and the sd "
        "card for it.")
    assert "the files I can read and the" not in out2.lower(), out2
    assert out2.lower().count("files i can read") == 1, out2
    keep = "I looked in the files I can read."
    assert _no_invented_hardware(keep) == keep


def test_the_three_research_loop_probes(tmp_path):
    from solus.agent import _no_invented_hardware, _file_gist
    # a bare mention of the phone is not a storage claim
    plain = "Nothing on the phone."
    assert _no_invented_hardware(plain) == plain
    # a reply that already names its source gets no second line
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})

    class Ctx:
        fetched_urls = ["https://www.makemytrip.com/a", "https://ixigo.com/b"]
    app._front_ctx = Ctx()
    reply = "Delhi fares: NY-DEL USD 1,489 nonstop. Sources: makemytrip."
    assert app._back_verify_line(reply) == reply
    srv.stop()
    # a short item in an items section survives
    f = tmp_path / "trip.md"
    f.write_text("# Trip\n\n## What to bring\n\n- Passport\n- Phone charger\n"
                 "- Keys\n", encoding="utf-8")
    gist = _file_gist(str(f))
    assert "Keys" in gist, gist


# ---- 12-09 routing: a local file is read, never researched ----


def test_a_named_local_file_is_read_here_never_researched(tmp_path):
    d = tmp_path / "localfile"
    d.mkdir(parents=True, exist_ok=True)
    (d / "solus66.log").write_text("boot ok\nERROR disk full\n")
    app = _drive(tmp_path, ["summarize the file solus66.log"], "localfile")
    out = " ".join(_texts(app))
    assert "solus66.log is 2 lines" in out, out
    assert "ERROR disk full" in out, out
    assert "researching" not in out.lower(), out
    assert not app.store.tasks(), app.store.tasks()


def test_a_single_error_is_counted_in_the_singular(tmp_path):
    from solus.agent import _file_read_answer
    out = _file_read_answer("incident.log",
                            "boot\nERROR disk full\nWARN slow\n",
                            "summarize incident.log")
    assert "1 line mentions an error or a failure" in out, out
    assert "1 mentions a warning" in out, out
    assert "1 line mention an" not in out, out


def test_a_missing_local_file_is_reported_not_researched(tmp_path):
    app = _drive(tmp_path, ["summarize the file solus66.log"], "missingfile")
    out = " ".join(_texts(app))
    assert "I don't have solus66.log" in out, out
    assert "something broke" not in out.lower(), out
    assert not app.store.tasks(), app.store.tasks()


def test_a_local_file_ask_is_never_fast_delegated(tmp_path):
    from solus.agent import _clear_work, _local_file_read
    assert _local_file_read("summarize the file solus66.log") == "solus66.log"
    assert _local_file_read("read notes.txt") == "notes.txt"
    assert _local_file_read("check the server.log for errors") == "server.log"
    # positive controls: a file to make, a page, and a plain ask stay out
    assert not _local_file_read("write a file notes.txt with the word world")
    assert not _local_file_read("make a text file summary.txt")
    assert not _local_file_read("open https://example.com/a.json and tell me")
    assert not _local_file_read("compare the two plans")
    assert not _local_file_read("flights, send me a PDF")
    assert not _clear_work("summarize the file solus66.log")
    # a filename that happens to hold a write verb is still a file to read
    assert _local_file_read("read draft.md") == "draft.md"
    assert _local_file_read("explain build.log to me") == "build.log"
    assert _local_file_read("what's in make.txt") == "make.txt"
    assert not _local_file_read("delete the file old.json")


def test_a_generic_failure_names_the_work_instead_of_a_shrug(tmp_path):
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("summarise the file solus66.log", "b",
                                origin_msg=4)
    run(app._deliver({"task_id": tid, "ok": False, "text": "", "files": []}))
    srv.stop()
    out = " ".join(_texts(app))
    assert "something broke on my side" not in out.lower(), out
    assert "summarise the file solus66.log" in out.lower(), out
    assert "try it again" in out.lower(), out


def test_a_new_ask_never_inherits_the_previous_asks_time(tmp_path):
    from solus.agent import _drop_inherited_time
    assert _drop_inherited_time(
        "Flights at 9am IST in PDF", "flights, send me a PDF") == \
        ("Flights in PDF", 1)
    # positive control: the time he did say stays exactly as it was
    assert _drop_inherited_time(
        "Flights at 9am IST in PDF",
        "flights at 9am IST, send me a PDF")[1] == 0
    app, srv = make_app(tmp_path, [])
    app._start_worker = lambda *a, **k: None      # no job: only the record
    app._live_turn_text = "flights, send me a PDF"
    run(app.delegate("Flights at 9am IST in PDF",
                     "at 9am IST, send me a PDF", origin=None))
    row = app.store.task_get(1)
    srv.stop()
    assert "9am" not in row["title"].lower(), row["title"]
    assert "9am" not in (row["brief"] or "").lower(), row["brief"]


def test_one_message_starts_one_worker_however_it_is_worded(tmp_path):
    from solus.agent import _same_ask
    assert _same_ask("Flights, send me PDF", "flights PDF")
    # positive controls: two different asks in one message stay two
    assert not _same_ask("Flights, send me PDF", "Goa itinerary")
    assert not _same_ask("write the goa itinerary", "email it to bob")
    app, srv = make_app(tmp_path, [])
    app._start_worker = lambda *a, **k: None
    run(app.delegate("Flights, send me PDF", "flights, send me a PDF",
                     origin=7))
    second = run(app.delegate("flights PDF", "flights, send me a PDF",
                              origin=7))
    rows = app.store.db.execute("SELECT id FROM tasks").fetchall()
    srv.stop()
    assert len(rows) == 1, [r["id"] for r in rows]
    assert second == rows[0]["id"]


def test_a_flight_ask_with_no_origin_never_searches(tmp_path, monkeypatch):
    """live 12-09: "what flights at 9am IST" ran a web search and came back
    with an invented Istanbul-Zurich route. The guard has to sit where the
    search is issued, not only on the reply."""
    import json as _json
    from solus import tools
    from solus.agent import _TURN_TEXT
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    called = []

    async def fake_run(name, args, ctx, app=None):
        called.append(name)
        return "ok"

    monkeypatch.setattr(tools, "run_tool", fake_run)
    app._delegated_this_turn = False
    app._seen_this_turn = False
    _TURN_TEXT.set("what flights at 9am IST")
    out = run(app._front_tool_inner({"function": {
        "name": "web_search",
        "arguments": _json.dumps({"query": "flights 9am IST"})}}))
    # positive control: the same call once he has named an origin
    _TURN_TEXT.set("make a flight PDF from pune to delhi at 9am IST")
    run(app._front_tool_inner({"function": {
        "name": "web_search",
        "arguments": _json.dumps({"query": "flights pune delhi"})}}))
    srv.stop()
    assert called == ["web_search"], called
    assert "no city he is flying from" in out, out


def test_a_count_of_running_tasks_is_replaced_with_their_names(tmp_path):
    """live 12-09: "Both tasks are now running." tells him a number, not
    the work. Bounded both ways: a count above one, a running verb, and
    two real tasks to name."""
    app, srv = make_app(tmp_path, [])
    app._start_worker = lambda *a, **k: None
    run(app.delegate("Goa PDF", "the goa pdf", origin=11))
    run(app.delegate("Flight list", "the flight list", origin=12))
    out = app._back_running_names("Both tasks are now running.")
    # negatives: ordinary sentences about work are untouched
    for keep in ("3 tasks finished while you were out.",
                 "two tasks are queued",
                 "both files were processed",
                 "1 task is running.",
                 "Two tasks are running: the Goa PDF and the flight list."):
        assert app._back_running_names(keep) == keep, keep
    srv.stop()
    assert "Goa PDF" in out and "Flight list" in out, out
    assert "Both tasks" not in out, out


def test_a_reminder_needs_his_own_reminder_words(tmp_path):
    """live 12-09: "flights, send me a PDF" produced "Reminder set for
    7:41 PM (in 5 minutes): PDF generation task started - task ID 1". He
    asked for no reminder, and no string he reads carries a task id."""
    import json as _json
    from solus.agent import _TURN_TEXT
    from solus.tools import _no_task_ids
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    app._delegated_this_turn = False
    app._seen_this_turn = False
    _TURN_TEXT.set("flights, send me a PDF")
    out = run(app._front_tool_inner({"function": {
        "name": "set_reminder",
        "arguments": _json.dumps({
            "minutes": 5,
            "text": "PDF generation task started - task ID 1"})}}))
    assert "asks for no reminder" in out, out
    assert app.store.reminders_upcoming(10) == [], "a reminder was set"
    # positive control: his own words do set one
    _TURN_TEXT.set("remind me in 10 minutes to call the bank")
    run(app._front_tool_inner({"function": {
        "name": "set_reminder",
        "arguments": _json.dumps({"minutes": 10,
                                  "text": "call the bank"})}}))
    assert app.store.reminders_upcoming(60), "his own reminder was refused"
    srv.stop()
    # the id scrub, in both directions
    assert _no_task_ids("PDF generation task started - task ID 1") == \
        "PDF generation task started"
    assert _no_task_ids("flight list (task 4)") == "flight list"
    assert _no_task_ids("#1 priority: call the bank") == \
        "#1 priority: call the bank"
    # the cue covers his other ways of asking, and stays off plain asks
    from solus.tools import _REMIND_CUE
    assert _REMIND_CUE.search("if i don't send you the visa docs tonight, "
                              "check back with me tomorrow evening")
    assert _REMIND_CUE.search("nudge me at 6pm")
    assert not _REMIND_CUE.search("flights, send me a PDF")
    assert not _REMIND_CUE.search("check the file solus66.log")


def test_a_reminder_he_asked_for_in_other_words_is_still_set(tmp_path):
    """A word list alone refuses the asks where the time carries the
    request, and being ignored is worse than being reminded unasked."""
    from solus.tools import _reminder_asked
    for ask in ("tell me at 6 to call mom", "6pm call mom",
                "ping me at 5 about the visa", "at 6 remind me",
                "remind at 6", "remind me to call mom at 6",
                "remind me in 5 minutes", "nudge me at 6pm"):
        assert _reminder_asked(ask), ask
    # a work ask that happens to name a time is not a reminder, and a
    # question is never one: this is the side door that reopened the
    # invented reminder
    for no in ("flights, send me a PDF", "check the file solus66.log",
               "compare the two plans", "send me a PDF tomorrow",
               "email the report tomorrow", "check the price at 9am",
               "tell me at 6 what the weather is",
               "what flights at 9am IST", "order a pizza at 8pm"):
        assert not _reminder_asked(no), no


def test_the_same_request_always_gets_the_same_label(tmp_path):
    """live 12-09: the same input gave "Generate flight PDF" three times
    and "Send flight PDFs" twice, so the label depended on the model."""
    from solus.agent import _canonical_title
    assert _canonical_title("Generate flight PDF") == "Flight PDF"
    assert _canonical_title("Send flight PDFs") == "Flight PDF"
    assert _canonical_title("flight PDF") == "flight PDF"   # case kept
    assert _canonical_title("Goa PDF") == "Goa PDF"
    app, srv = make_app(tmp_path, [])
    app._start_worker = lambda *a, **k: None
    run(app.delegate("Generate flight PDF", "b", origin=21))
    run(app.delegate("Send flight PDFs", "b2", origin=22))
    titles = [r["title"] for r in app.store.db.execute(
        "SELECT title FROM tasks ORDER BY id").fetchall()]
    srv.stop()
    assert titles == ["Flight PDF", "Flight PDF"], titles


def test_a_produced_file_that_never_registered_is_still_delivered(tmp_path):
    """live 12-09: the worker wrote december-2026-flight-schedule.pdf and
    nothing was sent, 0 of 5 runs, because delivery trusted the
    registration list instead of the disk."""
    import os
    pytest.importorskip("pypdf")
    from pypdf import PdfWriter
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("flight PDF", "flights, send me a PDF",
                                origin_msg=3)
    scr = os.path.join(app.cfg.data_dir, "out", f"w{tid}")
    os.makedirs(scr, exist_ok=True)
    pdf = os.path.join(scr, "december-2026-flight-schedule.pdf")
    w = PdfWriter()
    for _ in range(20):                      # over the 1KB stub floor
        w.add_blank_page(width=200, height=200)
    with open(pdf, "wb") as fh:
        w.write(fh)
    run(app._deliver({"task_id": tid, "ok": True, "text": "done",
                      "files": []}))
    srv.stop()
    docs = [b for k, b in app.tg.sent if k == "doc"]
    texts = " ".join(b for k, b in app.tg.sent if k == "text")
    assert docs, [k for k, _ in app.tg.sent]
    assert "december-2026-flight-schedule.pdf" in " ".join(docs), docs
    assert "Couldn't finish" not in texts, texts


def test_a_failure_with_a_file_on_disk_never_claims_nothing_was_made(tmp_path):
    """live 12-09: "That one failed: no pdf was produced" with three files
    on disk. A claim about an artefact is only allowed when the list is
    empty."""
    import os
    pytest.importorskip("pypdf")
    from pypdf import PdfWriter
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("flight PDF", "flights, send me a PDF",
                                origin_msg=3)
    scr = os.path.join(app.cfg.data_dir, "out", f"w{tid}")
    os.makedirs(scr, exist_ok=True)
    w = PdfWriter()
    for _ in range(20):
        w.add_blank_page(width=200, height=200)
    with open(os.path.join(scr, "flight_report.pdf"), "wb") as fh:
        w.write(fh)
    run(app._deliver({"task_id": tid, "ok": False,
                      "text": "no pdf was produced", "files": []}))
    srv.stop()
    texts = " ".join(b for k, b in app.tg.sent if k == "text")
    assert "no pdf was produced" not in texts, texts
    assert "stopped before it finished" in texts, texts


def test_a_missing_value_is_never_the_whole_message(tmp_path):
    """live 12-09: the entire message was the word "null" in 2 of 5 runs."""
    import os
    from solus.agent import _NULL_TEXT, _plain_reason
    assert _NULL_TEXT.match("null") and _NULL_TEXT.match(" None ")
    assert not _NULL_TEXT.match("null and void")
    assert _plain_reason("null") == "the job came back with nothing to say"
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("flight PDF", "flights, send me a PDF",
                                origin_msg=3)
    pytest.importorskip("pypdf")
    from pypdf import PdfWriter
    txt = os.path.join(app.cfg.data_dir, "out", f"w{tid}", "flight_list.pdf")
    os.makedirs(os.path.dirname(txt), exist_ok=True)
    _w = PdfWriter()
    for _ in range(20):
        _w.add_blank_page(width=200, height=200)
    with open(txt, "wb") as fh:
        _w.write(fh)
    run(app._deliver({"task_id": tid, "ok": True, "text": "null",
                      "files": []}))
    tid2 = app.store.task_create("flight PDF 2", "flights, send me a PDF",
                                 origin_msg=4)
    run(app._deliver({"task_id": tid2, "ok": False, "text": "null",
                      "files": []}))
    srv.stop()
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert not any(t.strip().lower() == "null" for t in texts), texts
    assert any("flight_list.pdf" in t for t in texts), texts


def test_a_deliverable_is_never_swallowed_for_its_name(tmp_path):
    """live 12-09: "flight_report.pdf" was dropped as bookkeeping. The
    question is what else the name rule swallows, so every name a
    deliverable could plausibly carry is pinned in both directions."""
    from solus.agent import _internal_artifact
    # a document is a deliverable whatever it is called
    for n in ("flight_report.pdf", "summary.pdf", "output.pdf", "final.pdf",
              "draft.pdf", "results.csv", "report.docx", "summary.docx",
              "final.xlsx"):
        assert not _internal_artifact(n, False), n
    # a text file he asked for is a deliverable whatever it is called
    for n in ("summary.txt", "final_report.txt", "output.txt", "notes.txt",
              "draft.txt", "notes.md", "data.json"):
        assert not _internal_artifact(n, True), n
    # the worker's own bookkeeping stays internal in both directions
    for n in ("temp.txt", "scratch.txt", "log.txt", "report_task_1.txt"):
        assert _internal_artifact(n, True), n
    # a text file he did not ask for stays internal
    for n in ("summary.txt", "final_report.txt", "notes.md"):
        assert _internal_artifact(n, False), n


def test_a_file_ask_attaches_the_file_whether_or_not_there_is_prose(tmp_path):
    """live 12-09: three of five runs answered with a sentence about the
    work and attached nothing. Prose describes the file, it never replaces
    it - registered or not."""
    import os
    pytest.importorskip("pypdf")
    from pypdf import PdfWriter
    app, srv = make_app(tmp_path, [])
    prose = ("I compiled flight options departing at IST into a PDF "
             "document.")

    def _pdf(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        w = PdfWriter()
        for _ in range(20):
            w.add_blank_page(width=200, height=200)
        with open(path, "wb") as fh:
            w.write(fh)

    # 1. prose plus a registered file
    tid1 = app.store.task_create("flight PDF", "flights, send me a PDF",
                                 origin_msg=3)
    reg = os.path.join(app.cfg.data_dir, "out", f"w{tid1}", "registered.pdf")
    _pdf(reg)
    run(app._deliver({"task_id": tid1, "ok": True, "text": prose,
                      "files": [reg]}))
    # 2. prose plus a file on disk the worker never registered
    tid2 = app.store.task_create("flight PDF 2", "flights, send me a PDF",
                                 origin_msg=4)
    _pdf(os.path.join(app.cfg.data_dir, "out", f"w{tid2}", "loose.pdf"))
    run(app._deliver({"task_id": tid2, "ok": True, "text": prose,
                      "files": []}))
    srv.stop()
    docs = [b for k, b in app.tg.sent if k == "doc"]
    assert any(d.endswith("registered.pdf") for d in docs), docs
    assert any(d.endswith("loose.pdf") for d in docs), docs


def test_the_scan_finds_a_file_written_to_an_absolute_path(tmp_path):
    """an abs-path write lands under <scratch>/rootfs/... after the
    reroute, deeper than the scan used to walk, so the file it was added
    to find was the one it could not see (live 12-09, runs 2/3/5)."""
    import os
    pytest.importorskip("pypdf")
    from pypdf import PdfWriter
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("flight PDF", "flights, send me a PDF",
                                origin_msg=3)
    deep = os.path.join(app.cfg.data_dir, "out", f"w{tid}", "rootfs",
                        "data", "out", f"w{tid}")
    os.makedirs(deep, exist_ok=True)
    w = PdfWriter()
    for _ in range(20):
        w.add_blank_page(width=200, height=200)
    with open(os.path.join(deep, "abs_flight.pdf"), "wb") as fh:
        w.write(fh)
    run(app._deliver({"task_id": tid, "ok": True,
                      "text": "I compiled the options into a PDF.",
                      "files": []}))
    srv.stop()
    docs = [b for k, b in app.tg.sent if k == "doc"]
    assert any(d.endswith("abs_flight.pdf") for d in docs), docs


def test_a_flight_ask_with_no_origin_is_never_a_job(tmp_path):
    """live 12-09: a no-origin flight ask reached a worker, which invented
    an airport and returned a plausible document about it."""
    import json as _json
    from solus.agent import _TURN_TEXT, _clear_work
    assert not _clear_work("make a flight PDF for 9am IST")
    assert _clear_work("make a flight PDF from pune to delhi at 9am IST")
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}]})
    app._delegated_this_turn = False
    app._seen_this_turn = False
    _TURN_TEXT.set("make a flight PDF for 9am IST")
    out = run(app._front_tool_inner({"function": {
        "name": "delegate_task",
        "arguments": _json.dumps({"title": "Flight PDF",
                                  "brief": "flights at 9am IST"})}}))
    assert "not delegated" in out, out
    assert not app.store.tasks(), app.store.tasks()
    # positive control: with an origin the job is created
    _TURN_TEXT.set("flights from pune to delhi at 9am IST")
    run(app._front_tool_inner({"function": {
        "name": "delegate_task",
        "arguments": _json.dumps({"title": "Flight PDF",
                                  "brief": "flights pune delhi"})}}))
    assert app.store.tasks(), "the grounded ask was refused"
    srv.stop()


def test_delivery_announces_itself_and_the_status_word_is_honest(tmp_path):
    """a done turn's delivery was invisible in the log for a whole evening
    of theories, and the status word claimed a delivery before anything
    was sent."""
    import inspect
    from solus import agent as _ag
    app, srv = make_app(tmp_path, [])
    seen = []
    orig = app.trace

    def spy(ev, **kw):
        seen.append(ev)
        return orig(ev, **kw)

    app.trace = spy
    tid = app.store.task_create("flight PDF", "flights, send me a PDF",
                                origin_msg=3)
    run(app._deliver({"task_id": tid, "ok": True, "text": "Done.",
                      "files": []}))
    srv.stop()
    assert "deliver_in" in seen, seen
    src = inspect.getsource(_ag.Solus._forced_final)
    assert '"delivered"' not in src and '"filed"' in src, src[:200]


def test_a_skipped_file_says_which_rule_and_what_it_was_called(tmp_path):
    """eight internal_files_skipped in one evening with no way to tell
    which rule fired or on what file."""
    from solus.agent import _internal_reason
    assert _internal_reason("flight_report.pdf", False) == ""
    assert _internal_reason("blocked-reason.md", True) == "block_note"
    assert _internal_reason("final_report.txt", True) == ""
    assert _internal_reason("final_report.txt", False) == "report_name"
    assert _internal_reason("summary.txt", False) == "bookkeeping"
    assert _internal_reason("report_task_1.txt", True) == "task_name"
    app, srv = make_app(tmp_path, [])
    seen = []
    orig = app.trace

    def spy(ev, **kw):
        if ev == "internal_files_skipped":
            seen.append(kw)
        return orig(ev, **kw)

    app.trace = spy
    tid = app.store.task_create("flight PDF", "flights, send me a PDF",
                                origin_msg=3)
    run(app._deliver({"task_id": tid, "ok": True, "text": "Done.",
                      "files": ["/tmp/blocked-reason.md"]}))
    srv.stop()
    assert seen and seen[0]["names"] == ["blocked-reason.md"], seen
    assert seen[0]["why"] == ["block_note"], seen

def test_one_assembly_point_merges_what_was_named_and_what_is_there(tmp_path):
    """five delivery bugs in one evening, each in a different place: the
    registered list, the disk scan, the internal filter and the stub check
    now run once, so a second deliverable is not lost because a first one
    was named, a name that only resolves inside the scratch is still sent,
    and a name that resolves nowhere is a logged drop instead of a path
    that does not exist."""
    import os
    pytest.importorskip("pypdf")
    from pypdf import PdfWriter
    app, srv = make_app(tmp_path, [])

    def _pdf(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        w = PdfWriter()
        for _ in range(20):
            w.add_blank_page(width=200, height=200)
        with open(path, "wb") as fh:
            w.write(fh)

    seen = []
    orig = app.trace
    app.trace = lambda ev, **kw: (seen.append((ev, kw)), orig(ev, **kw))[1]
    tid = app.store.task_create("flight PDF", "flights, send me two PDFs",
                                origin_msg=3)
    d = os.path.join(app.cfg.data_dir, "out", f"w{tid}")
    _pdf(os.path.join(d, "first.pdf"))
    _pdf(os.path.join(d, "second.pdf"))
    # first is named by bare name (resolves only in the scratch), second is
    # never named at all, ghost resolves nowhere
    run(app._deliver({"task_id": tid, "ok": True,
                      "text": "Both files are attached.",
                      "files": ["first.pdf", "ghost.pdf"]}))
    # a done turn whose line came back empty still hands over the file
    tid2 = app.store.task_create("flight PDF 2", "flights, send me a PDF",
                                 origin_msg=4)
    _pdf(os.path.join(app.cfg.data_dir, "out", f"w{tid2}", "quiet.pdf"))
    run(app._deliver({"task_id": tid2, "ok": True, "text": "",
                      "files": []}))
    srv.stop()
    docs = [b for k, b in app.tg.sent if k == "doc"]
    assert any(x.endswith("first.pdf") for x in docs), docs
    assert any(x.endswith("second.pdf") for x in docs), docs
    assert any(x.endswith("quiet.pdf") for x in docs), docs
    assert not any(x.endswith("ghost.pdf") for x in docs), docs
    sets = [kw for ev, kw in seen if ev == "deliver_set"]
    assert sets and sets[0]["registered"] == 2, sets
    assert "ghost.pdf" in sets[0]["dropped"], sets
    assert "not_on_disk" in sets[0]["why"], sets

def test_the_queue_hand_off_is_traced_on_both_sides(tmp_path):
    """a done run showed task_finish then turn_end then the next boot with
    no delivery between them, and neither side of the results queue was
    logged: a put with no get and a get with no put looked identical."""
    app, srv = make_app(tmp_path, [])
    seen = []
    orig = app.trace
    app.trace = lambda ev, **kw: (seen.append((ev, kw)), orig(ev, **kw))[1]
    tid = app.store.task_create("flight PDF", "flights, send me a PDF",
                                origin_msg=3)
    # the worker's own put, then the loop's get, in that order
    app._trace_queue("results_put",
                     {"task_id": tid, "ok": True, "text": "done",
                      "files": []}, src="worker")
    run(app._deliver({"task_id": tid, "ok": True, "text": "Done.",
                      "files": []}))
    srv.stop()
    evs = [e for e, _k in seen]
    assert "results_put" in evs, evs
    assert "deliver_in" in evs, evs
    put = [k for e, k in seen if e == "results_put"][0]
    assert put["id"] == tid and put["src"] == "worker", put
    assert "qsize" in put, put

def test_the_line_about_a_delivery_agrees_with_the_attach(tmp_path):
    """live 12-09: the draft arrived attached and the line he read said
    "The drafted content remains unsent." - the same lie as "no pdf was
    produced", in a sentence instead of an attachment."""
    import os
    pytest.importorskip("pypdf")
    from pypdf import PdfWriter
    from solus.agent import _cut_unsent_claim, _NON_DELIVERY_CLAIM
    assert _NON_DELIVERY_CLAIM.search("The drafted content remains unsent.")
    assert not _NON_DELIVERY_CLAIM.search("The draft is attached.")
    assert _cut_unsent_claim(
        "The list is ready. The drafted content remains unsent."
    ) == "The list is ready."
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("shopping list", "make me a shopping list "
                                "as a PDF", origin_msg=3)
    d = os.path.join(app.cfg.data_dir, "out", f"w{tid}")
    os.makedirs(d, exist_ok=True)
    w = PdfWriter()
    for _ in range(20):
        w.add_blank_page(width=200, height=200)
    with open(os.path.join(d, "shopping.pdf"), "wb") as fh:
        w.write(fh)
    run(app._deliver({"task_id": tid, "ok": True,
                      "text": "The list is ready. The drafted content "
                              "remains unsent.",
                      "files": [os.path.join(d, "shopping.pdf")]}))
    srv.stop()
    texts = _texts(app)
    joined = " ".join(texts).lower()
    assert "unsent" not in joined, texts
    assert "attached" in joined and "shopping.pdf" in joined, texts

def test_the_instruction_word_is_not_part_of_the_fact():
    """live 12-09: "remember my delhi flight is on monday 14 dec" was
    stored as "the remember my delhi flight is on Monday 14 Dec 2026", so
    the answer quoted the instruction back at him."""
    from solus.tools import _strip_imperative
    assert _strip_imperative(
        "the remember my delhi flight is on Monday 14 Dec 2026"
    ) == "my delhi flight is on Monday 14 Dec 2026"
    assert _strip_imperative(
        "Remember that his sister's name is Ana"
    ) == "his sister's name is Ana"
    assert _strip_imperative("Save: he hates coriander") == "he hates coriander"
    # a fact that merely starts with the word is left alone
    assert _strip_imperative("notes app password rotation is monthly") == \
        "notes app password rotation is monthly"

def test_a_day_question_is_answered_not_quoted_back(tmp_path):
    """live 12-09: "when is my delhi flight" came back "You told me: the
    remember my delhi flight is on Monday 14 Dec 2026." - the instruction
    word quoted as if it were part of the fact."""
    from solus.agent import _day_answer
    assert _day_answer(
        "the remember my delhi flight is on Monday 14 Dec 2026"
    ) == "Your delhi flight is on Monday 14 Dec 2026."
    assert _day_answer("my sister's wedding is on 3 March") == \
        "Your sister's wedding is on 3 March."
    assert _day_answer("the tablecraft shoot is on Monday") == \
        "Tablecraft shoot is on Monday."
    assert "remember" not in _day_answer(
        "Remember that my visa appointment is on 8 January")
    app, srv = make_app(tmp_path, {"front": []})
    app.store.remember("fact", "the remember my delhi flight is on "
                        "Monday 14 Dec 2026", status="confirmed",
                       source="tool", trust="owner")
    run(app._handle_inner({"text": "when is my delhi flight",
                           "message_id": 41, "source": "telegram"}))
    srv.stop()
    sent = " ".join(_texts(app)).lower()
    assert sent, "nothing was sent"
    assert "remember" not in sent, sent
    assert "delhi flight is on monday 14 dec 2026" in sent, sent

def test_a_real_pdf_under_a_kilobyte_is_not_a_stub(tmp_path):
    """live 12-09, run 4: a real one-page build was judged a stub by a
    1024-byte size floor, the task was marked failed and the owner was
    told the pdf did not come out right while it sat on disk."""
    import os
    pytest.importorskip("pypdf")
    from pypdf import PdfWriter
    from solus.agent import _pdf_verdict
    small = tmp_path / "small.pdf"
    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    with open(small, "wb") as fh:
        w.write(fh)
    size = os.path.getsize(small)
    ok, why, facts = _pdf_verdict(str(small))
    assert ok, (size, why, facts)
    assert size < 1024, size          # the case the old floor rejected
    assert facts["pages"] >= 1, facts
    # a placeholder is still a placeholder
    fake = tmp_path / "fake.pdf"
    fake.write_bytes(b"x" * 40)
    assert _pdf_verdict(str(fake))[1] == "too_small"
    junk = tmp_path / "junk.pdf"
    junk.write_bytes(b"not a pdf at all" * 200)
    ok2, why2, facts2 = _pdf_verdict(str(junk))
    assert not ok2 and why2 == "unreadable", (why2, facts2)


def test_a_registered_absolute_sandbox_path_still_finds_its_file(tmp_path):
    """a worker registers the path it actually wrote, "/tmp/report.pdf",
    and the reroute puts it under the task's rootfs; the early return for
    absolute paths made that branch unreachable (live 12-09)."""
    import os
    pytest.importorskip("pypdf")
    from pypdf import PdfWriter
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("flight PDF", "flights, send me a PDF",
                                origin_msg=3)
    deep = os.path.join(app.cfg.data_dir, "out", f"w{tid}", "rootfs", "tmp")
    os.makedirs(deep, exist_ok=True)
    w = PdfWriter()
    for _ in range(20):
        w.add_blank_page(width=200, height=200)
    with open(os.path.join(deep, "deep.pdf"), "wb") as fh:
        w.write(fh)
    assert app._resolve_deliverable("/tmp/deep.pdf", tid).endswith(
        "rootfs/tmp/deep.pdf")
    assert app._resolve_deliverable("deep.pdf", tid).endswith(
        "rootfs/tmp/deep.pdf")
    assert app._resolve_deliverable("rootfs/tmp/deep.pdf", tid)
    # a name that is nowhere is still nowhere
    assert app._resolve_deliverable("/tmp/absent.pdf", tid) == ""
    srv.stop()


def test_a_file_message_carries_its_own_text(tmp_path):
    """every delivered file reached the owner as a message whose text was
    the four-letter string null, because the caption was empty."""
    import os
    pytest.importorskip("pypdf")
    from pypdf import PdfWriter
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("flight PDF", "flights, send me a PDF",
                                origin_msg=3)
    d = os.path.join(app.cfg.data_dir, "out", f"w{tid}")
    os.makedirs(d, exist_ok=True)
    w = PdfWriter()
    for _ in range(20):
        w.add_blank_page(width=200, height=200)
    with open(os.path.join(d, "overview.pdf"), "wb") as fh:
        w.write(fh)
    run(app._deliver({"task_id": tid, "ok": True,
                      "text": "I built the overview.",
                      "files": [os.path.join(d, "overview.pdf")]}))
    srv.stop()
    assert app.tg.captions and app.tg.captions[-1] == "overview.pdf", \
        app.tg.captions


def test_message_me_is_a_reminder_action_like_text_me():
    """live 12-09: "message me at 6 about the visa" was refused while
    "text me at 6" was accepted, for no reason the owner could see."""
    from solus.tools import _reminder_asked
    assert _reminder_asked("message me at 6 about the visa")
    assert _reminder_asked("text me at 6 about the visa")
    assert not _reminder_asked("email the report tomorrow")

def test_the_agents_own_question_never_counts_as_an_origin(tmp_path):
    """live 12-09: turn one asks which city he is flying from, the reply is
    indexed, the origin test sees the word "from" in that row and switches
    itself off, and turn two delegates a flight ask with no city."""
    from solus.agent import _no_origin_flight, _origin_known, \
        _flight_ask_no_origin

    class _Cur(list):
        def fetchall(self):
            return self

    class _DB:
        def __init__(self, rows):
            self.rows = rows

        def execute(self, q, args=()):
            return _Cur({"text": t} for t in self.rows)

    class _Store:
        def __init__(self, rows):
            self.db = _DB(rows)

    own_ask = ("Tell me which city you're flying from and I'll price the "
               "flights for you.")
    route = "my delhi flight is from pune on Monday 14 Dec 2026"
    # the agent's own sentence must not satisfy the test any more, and
    # neither does a question that merely contains the word "from"
    assert not _origin_known("flights, send me a PDF", _Store([own_ask]))
    assert _no_origin_flight("flights, send me a PDF", _Store([own_ask]))
    assert not _origin_known("which city am i flying from and when",
                             _Store([]))
    assert _origin_known("flights from pune to delhi", _Store([]))
    # a real route still counts, and no row at all still refuses
    assert not _no_origin_flight("flights, send me a PDF", _Store([route]))
    assert _no_origin_flight("flights, send me a PDF", _Store([]))
    # a possessive statement about a flight is not a flight ask
    assert not _flight_ask_no_origin(
        "my flight is tomorrow, what should I pack?", _Store([]))


def test_a_flight_ask_with_no_city_is_asked_again_and_builds_nothing(tmp_path):
    """the sequence he actually runs: "what flights at 9am IST" then
    "flights, send me a PDF", never naming a city. The first ask asks; the
    second must ask again and produce nothing - no worker, no PDF."""
    app, srv = make_app(tmp_path, {"front": [{"content": "x"}] * 4,
                                   "worker": [{"content": "done"}] * 4})
    run(app._handle_inner({"text": "what flights at 9am IST",
                           "message_id": 51, "source": "telegram"}))
    first = _texts(app)
    assert first and "which city" in first[-1].lower(), first
    run(app._handle_inner({"text": "flights, send me a PDF",
                           "message_id": 52, "source": "telegram"}))
    second = _texts(app)[len(first):]
    assert second, "the second ask got no reply"
    assert "still need the city" in second[-1].lower(), second
    assert not app.store.tasks(), app.store.tasks()
    assert not [k for k, _v in app.tg.sent if k == "doc"]
    # the front door decides this turn before the model: the scripted
    # front lane is never entered (scripts/script_inventory.py)
    assert turns_called(srv) == {}, turns_called(srv)
    srv.stop()

def test_our_own_sentence_is_never_filed_as_his_fact(tmp_path):
    """the root of the origin bug: a memory row holding the agent's own
    question. Nothing may write our words into memory as something he
    said."""
    from solus.tools import _from_own_reply

    class _Cur:
        def __init__(self, row): self.row = row
        def fetchone(self): return self.row

    class _DB:
        def __init__(self, assistant, user):
            self.assistant, self.user = assistant, user
        def execute(self, q, args=()):
            role = (args or ("",))[0]
            content = self.assistant if role == "assistant" else self.user
            return _Cur({"content": content} if content else None)

    class _Store:
        def __init__(self, a, u): self.db = _DB(a, u)

    own = ("Tell me which city you're flying from and I'll price the "
           "flights for you.")
    assert _from_own_reply(_Store(own, "flights, send me a PDF"), own)
    # his own words are his, even when the reply repeats them back
    fact = "my delhi flight is on Monday 14 Dec 2026"
    assert not _from_own_reply(
        _Store("Noted - your delhi flight is on Monday 14 Dec 2026.",
               "remember my delhi flight is on monday 14 dec"), fact)
    assert not _from_own_reply(_Store("", fact), fact)
    # the half that was still broken: his message was on the same subject,
    # so a similarity score over every content word passed on its own and
    # our question was filed as his fact (live 12-09)
    assert _from_own_reply(_Store(
        own, "what flights are there from pune to delhi tomorrow"), own)
    assert _from_own_reply(_Store(
        own, "book me a flight to delhi on friday please"), own)
    # his own note still gets through, including one our model tidied up
    assert not _from_own_reply(_Store(
        "Noted - pune to delhi on Monday 14 Dec 2026.",
        "remember pune to delhi on monday 14 dec"),
        "pune to delhi on Monday 14 Dec 2026")

def test_an_answer_about_another_route_fails_honestly():
    """live 12-09, 0 of 15: a Pune-Delhi ask came back as Vietnam Airlines
    and Delta Cargo timetables, delivered as fact. The positive controls
    are the two legitimate shapes: a departures ask answered from a
    schedule, and a timings ask answered from one."""
    from solus.agent import _offtopic_missing, _offtopic_text
    ask = "flights from pune to delhi at 9am IST, send me a PDF"
    off = [{"text": "Vietnam Airlines timetable Hanoi to Saigon",
            "place": "https://vietnamairlines.example/timetable"},
           {"text": "Delta Cargo schedule Atlanta to Memphis",
            "place": "https://delta.example/cargo"}]
    assert _offtopic_missing("Here are the cheapest destinations.", ask,
                             off) == ["pune", "delhi"]
    line = _offtopic_text(["pune", "delhi"])
    assert "Pune" in line and "Delhi" in line and "couldn't find" in line
    # positive control 1: the sources cover the route he asked about
    on = [{"text": "Pune to Delhi departures 09:00 IndiGo 6E-204",
           "place": "https://flights.example/pnq-del"}]
    assert _offtopic_missing("Departures Pune to Delhi at 09:00.", ask,
                             on) == []
    # positive control 2: a timings ask with no place is never touched
    ask2 = "what are the departure timings for the visa appointment"
    assert _offtopic_missing("Timings are 09:00 to 12:00.", ask2, off) == []
    # and a place named only in a source still counts as covered
    assert _offtopic_missing("Two carriers serve it.", ask,
                             [{"text": "Pune Delhi daily", "place": ""}]) == []

def test_a_file_named_pdf_holds_a_real_pdf(tmp_path):
    """live 12-09, B1: a ten-row schedule was written as plain text under a
    .pdf name, so the stub check held it back and he was told the pdf did
    not come out right. A file whose extension lies is a lie."""
    import os
    pytest.importorskip("pypdf")          # it counts pages, which needs a reader
    from solus import tools as T
    from solus.agent import _pdf_verdict
    from types import SimpleNamespace
    from solus import docgen
    out = tmp_path / "schedule.pdf"
    docgen.build_pdf("Schedule", "1. 6E-204 09:00\n2. AI-805 11:00",
                     str(out), data_dir=str(tmp_path))
    ok, why, facts = _pdf_verdict(str(out))
    assert ok and facts["pages"] >= 1, (why, facts)
    with open(out, "rb") as fh:
        assert fh.read(5) == b"%PDF-"
    # the write path: text asked to be a .pdf becomes a real one
    root = tmp_path / "data"
    (root / "out").mkdir(parents=True, exist_ok=True)
    ctx = SimpleNamespace(
        files=[], searches=1, fetches=1, task_id=None, store=None,
        data_path=lambda p: str((root / p).resolve()),
        trace=lambda *a, **k: None, is_worker=True)
    ctx.data_path = lambda p=".": str((root / p).resolve())
    msg = T._write_file({"path": "out/schedule.pdf",
                         "content": "1. 6E-204 09:00\n2. AI-805 11:00"},
                        ctx, None)
    assert "real pdf" in msg.lower(), msg
    made = [f for f in ctx.files if f.endswith(".pdf")]
    assert made and _pdf_verdict(made[0])[0], ctx.files

def test_an_airline_must_match_the_flight_number_it_is_attached_to():
    """live 12-09, B3: "Air India Express 6E 6671 at 12:10 AM", where 6E is
    IndiGo. He would have believed it."""
    from solus.agent import _fix_airline_labels
    out, fixes = _fix_airline_labels("Air India Express 6E 6671 at 12:10 AM")
    assert "IndiGo 6E 6671" in out, out
    assert fixes and fixes[0][3] == "Air India Express"
    # a correct label is left exactly as it is
    for good in ("IndiGo 6E 204", "Air India AI 803",
                 "Air India Express IX 1084", "Akasa Air QP 1804",
                 "Emirates EK 507"):
        assert _fix_airline_labels(good)[0] == good, good
    # a number with no airline named near it is left alone
    assert _fix_airline_labels("6E 6671 departs at 06:15")[0] == \
        "6E 6671 departs at 06:15"


def test_an_answer_must_name_a_departure_near_the_time_he_asked_for():
    """live 12-09, B3: a 9 AM question answered with the first flight of
    the day ("12:10 AM (first of the day) and other morning flights start
    from about 6:15 AM"), presented as around 9 AM."""
    from solus.agent import _back_asked_time
    ask = "what flights from pune to delhi at 9am IST"
    reply = ("The earliest departure at around 9 AM IST is Air India "
             "Express 6E 6671 at 12:10 AM and other morning flights start "
             "from about 6:15 AM.")
    out, added = _back_asked_time(reply, ask)
    assert added and "None of the departures" in out, out
    assert "9am" in out
    # positive control: a departure near the time he asked for
    near = "IndiGo 6E 204 departs 08:55 and reaches Delhi by 11:05."
    assert _back_asked_time(near, ask) == (near, False)
    # an answer that already says nothing is near is left alone
    hedge = ("No departures near 9 AM. The closest are 06:15 and 23:40.")
    assert _back_asked_time(hedge, ask) == (hedge, False)
    # an ask with no time is never touched
    assert _back_asked_time(near, "flights from pune to delhi") == (near, False)

def test_a_missing_renderer_is_a_known_condition_not_a_hunt(tmp_path, monkeypatch):
    """live 12-09: one head produced a real PDF, markdown under a .pdf name
    and a bare .txt, because the worker was hunting the filesystem for a
    renderer mid-task. The renderer is pinned and checked once."""
    from types import SimpleNamespace
    from solus import docgen, tools as T
    assert docgen.available() is True          # fpdf2 on this box
    monkeypatch.setattr(docgen, "_HAVE", False)
    assert docgen.available() is False
    seen = []
    ctx = SimpleNamespace(
        files=[], searches=1, fetches=1, task_id=None, store=None,
        trace=lambda ev, **k: seen.append(ev), is_worker=True,
        data_path=lambda p=".": str(tmp_path / p))
    msg = T._pdf({"kind": "prose", "title": "t", "body": "b", "filename": "x.pdf"}, ctx, None)
    assert "no pdf renderer" in msg and ".txt" in msg, msg
    assert "pdf_renderer_missing" in seen, seen

def test_our_machinery_never_speaks_to_him():
    """live 12-09, B2: the report carried "The front agent can attach
    ..." - a worker's note about our own plumbing, in his message."""
    from solus.agent import _strip_internal_wording
    out = _strip_internal_wording(
        "The fares are from ixigo. The front agent can attach the PDF to "
        "this reply. Times are local.")
    assert "front agent" not in out.lower(), out
    assert "fares are from ixigo" in out.lower() and "times are local" in out.lower()
    # ordinary text is untouched
    for good in ("The worker strike cancelled two flights.",
                 "A front agent at the desk helped."):
        assert _strip_internal_wording(good) == good, good


def test_a_weekday_statement_resolves_from_the_date_it_is_given(tmp_path):
    """REG-707: the resolution must follow the date it is given, not the
    calendar it happens to run on.

    Checked at three injected dates - a Tuesday, a Saturday, and one across a
    month boundary - so a fix that only works on the day it was written fails
    here. The expected date is computed from the injected one, never written
    as a literal."""
    for when in ((2026, 12, 8), (2026, 12, 12), (2026, 1, 29)):
        d = tmp_path / f"{when[0]}-{when[1]}-{when[2]}"
        d.mkdir(parents=True, exist_ok=True)
        app, srv = make_app(d, {"front": [{"content": "ok"}] * 4})
        today = _freeze_today(app, when)
        want = _row_day(_next_day_from(today, 6))
        run(app.handle({"text": "the tablecraft shoot is on sunday",
                        "message_id": _mid()}))
        # the front door decides this turn before the model: the scripted
        # front lane is never entered (scripts/script_inventory.py)
        assert turns_called(srv) == {}, turns_called(srv)
        srv.stop()
        live = _live_day_rows(app, "tablecraft")
        assert len(live) == 1, (when, [r["text"] for r in live])
        assert want in live[0]["text"], (when, want, live[0]["text"])
        assert want != _row_day(today), (when, "a bare weekday is not today")


def test_a_reader_beats_the_size_floor(tmp_path):
    """The floor used to be asked before the reader, and the docstring promised
    the opposite ("a pdf that opens with at least one page is real whatever its
    size"). Measured: a hand-built 174-byte pdf with no xref table opens with one
    page, and the old order refused it as too_small. The reader now decides, and
    the floor is the stand-in only when there is no reader to ask."""
    import os
    import sys
    pytest.importorskip("pypdf")      # the accepted half needs a reader to open it
    from solus.agent import _pdf_verdict

    # 174 bytes, no xref table, startxref 0: pypdf opens it and counts one page
    tiny = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
            b"2 0 obj<</Type/Pages/Kids[3 0 R]>>endobj\n"
            b"3 0 obj<</Type/Page/Parent 2 0 R>>endobj\n"
            b"trailer<</Root 1 0 R>>\nstartxref\n0\n%%EOF")
    small = tmp_path / "tiny.pdf"
    small.write_bytes(tiny)
    assert os.path.getsize(small) < 200, os.path.getsize(small)
    ok, why, facts = _pdf_verdict(str(small))
    assert ok and facts.get("pages") == 1, (why, facts)
    # with no reader at all the floor stands in, and this file is under it
    saved = sys.modules.get("pypdf", "absent")
    sys.modules["pypdf"] = None
    try:
        ok2, why2, facts2 = _pdf_verdict(str(small))
    finally:
        if saved == "absent":
            sys.modules.pop("pypdf", None)
        else:
            sys.modules["pypdf"] = saved
    assert not ok2 and why2 == "too_small", (why2, facts2)
    # a placeholder is refused on both paths, and called too_small either way
    placeholder = tmp_path / "placeholder.pdf"
    placeholder.write_bytes(b"%PDF-1.4\n%%EOF\n")
    assert _pdf_verdict(str(placeholder))[1] == "too_small"
    # the smallest thing pypdf's own writer makes for a 1x1 page is 427 bytes,
    # well above the floor, so an ordinary build was never at risk
    from pypdf import PdfWriter
    w = PdfWriter()
    w.add_blank_page(width=1, height=1)
    built = tmp_path / "built.pdf"
    with open(built, "wb") as fh:
        w.write(fh)
    assert os.path.getsize(built) >= 400, os.path.getsize(built)
    ok3, why3, facts3 = _pdf_verdict(str(built))
    assert ok3 and facts3.get("pages") == 1, (why3, facts3)


def test_an_ack_that_never_went_out_leaves_no_row_and_is_not_marked(tmp_path):
    """A row that records a message must only exist if that message has an id.
    The ack wrote its own row after the send and marked the task acked whatever
    the send returned, so a send that came back with nothing left a row reading
    as a delivered line and an ack that would never be retried."""
    app, srv = make_app(tmp_path, [])
    tid = app.store.task_create("flight PDF", "flights, send me a PDF",
                                origin_msg=3)

    async def nothing(*a, **k):
        return 0

    app.tg.send = nothing
    ok = run(app._ack_task(tid, 3, "flights"))
    srv.stop()
    assert ok is False
    rows = [r[0] for r in app.store.db.execute(
        "SELECT content FROM messages WHERE role='assistant'").fetchall()]
    assert rows == [], rows
    assert not app.store.task_acked(tid), "the ack was marked although nothing went out"


def test_a_refused_route_line_leaves_the_task_unacked(tmp_path):
    """Marking a task told is a claim that he was told (main 12-17).

    A route that speaks its own line and then delegates marks the task acked
    so the delegate does not promise the same work twice. That mark must
    follow the send, not the call: with the line refused, the task stays
    unacked, and the silence sweep is still able to speak for it. Marking it
    anyway would silence the only promise the ask ever had.
    """
    app, srv = make_app(tmp_path, {"front": [], "worker": [{"content": "x"}]})
    try:
        refused = run(app._delegate_after_own_line(
            "check the news", "check the news for him", 7, spoke=False))
        spoke = run(app._delegate_after_own_line(
            "check the sport", "check the sport for him", 8, spoke=True))
    finally:
        srv.stop()
    assert refused and not app.store.task_acked(refused), (
        "a refused line marked the task told, so nothing promises it")
    assert spoke and app.store.task_acked(spoke)


def test_a_granted_resume_does_not_also_get_a_start_line(tmp_path):
    """The resume line is the promise, and it says more than the ack can.

    Driven: before this, one grant produced three sends - "Resumed: read the
    drive folder (google drive granted).", then "Working on read the drive
    folder (resumed) now...", then the answer. The grant is the news; the
    start line repeated only that work had begun, four seconds later, for one
    more message. The route marks its own task told now, so the second line
    stands down, and a refused resume line leaves the task unacked.
    """
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}],
                                   "worker": [{"content": "STATUS: DONE\n"
                                                         "read it"}]})
    tid = app.store.task_create("read the drive folder", "read my drive")
    app.store.task_finish(tid, "blocked", "needs access", [])
    app.store.access_missing(tid, "permission", "google drive",
                             why="needs the folder shared")
    try:
        async def go():
            await app.handle({"text": "granted google drive access",
                              "message_id": 5})
            for _ in range(120):
                await asyncio.sleep(0.05)
                if len(app.tg.sent) >= 3:
                    break
        run(asyncio.wait_for(go(), timeout=40))
    finally:
        srv.stop()
    texts = [t for k, t in app.tg.sent if k == "text"]
    assert texts and texts[0].startswith("Resumed: read the drive folder"), texts
    assert not any(t.startswith("Working on read the drive folder") for t in texts), texts


def test_a_fresh_offer_yes_does_not_also_get_a_start_line(tmp_path):
    """Same shape, and the offer's line is the more informative one: for a
    gone-file rebuild it names the file and the name it is saved under, which
    "Working on it now" cannot. Driven: three sends before, two after."""
    import json, time
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}],
                                   "worker": [{"content": "STATUS: DONE\n"
                                                         "rebuilt"}]})
    app.store.kv_set("fresh_offer", json.dumps({
        "title": "rebuild the report", "brief": "rebuild it as report-v2.pdf",
        "say": "Rebuilding it as report-v2.pdf.", "origin": 1,
        "expect": "report-v2.pdf", "ts": time.time()}))
    try:
        async def go():
            await app.handle({"text": "yes", "message_id": 2})
            for _ in range(120):
                await asyncio.sleep(0.05)
                if len(app.tg.sent) >= 3:
                    break
        run(asyncio.wait_for(go(), timeout=40))
    finally:
        srv.stop()
    texts = [t for k, t in app.tg.sent if k == "text"]
    assert texts and texts[0] == "Rebuilding it as report-v2.pdf.", texts
    assert not any(t.startswith("Working on rebuild the report") for t in texts), texts


def test_a_resume_line_is_the_one_the_close_edits(tmp_path):
    """The resume line is the task's progress line, so it is the line the
    close edits (main 12-17).

    Marking the task told in _delegate_after_own_line stood _ack_task down,
    and _ack_task was the only writer of a task's progress record. The record
    stayed empty, _milestone then stayed quiet (right - a second message was
    the defect) and _milestone_close returned at "not mid or not last", so
    the line he was holding was the one line nothing could ever edit. Driven
    before the fix: texts ["Resumed: read the drive folder (google drive
    granted).", "I couldn't find a reliable answer ..."], edits []. REG-699's
    rule - a line must end in the same state the answer does - on this route,
    which nothing tested.
    """
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}],
                                   "worker": [{"content":
                                               "I couldn't find a reliable "
                                               "answer for the folder, none "
                                               "of the files matched so I "
                                               "won't guess. STATUS: DONE"}]})
    tid = app.store.task_create("read the drive folder", "read my drive")
    app.store.task_finish(tid, "blocked", "needs access", [])
    app.store.access_missing(tid, "permission", "google drive",
                             why="needs the folder shared")
    try:
        async def go():
            await app.handle({"text": "granted google drive access",
                              "message_id": 5})
            for _ in range(200):
                rows = app.store.tasks()
                if rows and rows[0]["status"] in ("done", "failed"):
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.5)
        run(asyncio.wait_for(go(), timeout=60))
    finally:
        srv.stop()
    texts = [t for k, t in app.tg.sent if k == "text"]
    edits = [t for k, t in app.tg.sent if k == "edit"]
    assert texts and texts[0].startswith("Resumed: read the drive folder"), texts
    assert edits == ["Resumed: read the drive folder (google drive granted)"
                     " - no answer."], (texts, edits)
    # one promise line, and it is the resume line - no second one
    assert len([t for t in texts if t.startswith("Working on")]) == 0, texts


def test_a_fresh_offer_line_is_the_one_the_close_edits(tmp_path):
    """Same shape on the other route 78745a12 touched, and the same gap: the
    offer's line stood for ever with a not-found answer under it. Its words
    are kept, because for a gone-file rebuild the line names the file and the
    name it is saved under."""
    import json, time
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}],
                                   "worker": [{"content":
                                               "I couldn't find a reliable "
                                               "answer for the report, none "
                                               "of the results matched so I "
                                               "won't guess. STATUS: DONE"}]})
    app.store.kv_set("fresh_offer", json.dumps({
        "title": "rebuild the report", "brief": "rebuild it as report-v2.pdf",
        "say": "Rebuilding it as report-v2.pdf.", "origin": 1,
        "expect": "report-v2.pdf", "ts": time.time()}))
    try:
        async def go():
            await app.handle({"text": "yes", "message_id": 2})
            for _ in range(200):
                rows = app.store.tasks()
                if rows and rows[0]["status"] in ("done", "failed"):
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.5)
        run(asyncio.wait_for(go(), timeout=60))
    finally:
        srv.stop()
    texts = [t for k, t in app.tg.sent if k == "text"]
    edits = [t for k, t in app.tg.sent if k == "edit"]
    assert texts and texts[0] == "Rebuilding it as report-v2.pdf.", texts
    # the state word is the one this run ends in: the offer expects a pdf and
    # the mock produced none, so the run is stopped rather than a not-found
    # answer. What matters is that the edit lands on the route's own line.
    assert edits == ["Rebuilding it as report-v2.pdf - stopped."], (texts,
                                                                   edits)
    assert len([t for t in texts if t.startswith("Working on")]) == 0, texts


def test_an_idless_transport_does_not_get_a_second_promise(tmp_path):
    """A send that went out with no id is not a refused send (gate 2).

    _say returns the transport's answer, which is a message id where there is
    one: on the app channel the line DID go out and returns 0. Reading that 0
    as "refused" took the unacked branch, the delegate's start line fired, and
    the same ask cost two promise lines again - on the channel this whole
    branch exists to fix. The route asks _went_ok now, which is False only
    when the send really failed.
    """
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}],
                                   "worker": [{"content": "STATUS: DONE\n"
                                                         "read it"}]})
    app.tg.has_message_ids = False          # the app channel: no ids at all
    # the line goes out at once, so a start line that wrongly fires does so
    # before the instant mock answer can drop it
    app.cfg.ack_delay_s = 0.0
    orig = app.tg.send
    seen = []

    async def send(text, *a, **k):
        seen.append(str(text))
        await orig(text, *a, **k)
        return 0                            # it went out, with no id to give
    app.tg.send = send
    tid = app.store.task_create("read the drive folder", "read my drive")
    app.store.task_finish(tid, "blocked", "needs access", [])
    app.store.access_missing(tid, "permission", "google drive",
                             why="needs the folder shared")
    try:
        async def go():
            await app.handle({"text": "granted google drive access",
                              "message_id": 5})
            for _ in range(120):
                await asyncio.sleep(0.05)
                if len(seen) >= 3:
                    break
        run(asyncio.wait_for(go(), timeout=40))
    finally:
        srv.stop()
    assert seen and seen[0].startswith("Resumed: read the drive folder"), seen
    assert not any(t.startswith("Working on read the drive folder")
                   for t in seen), seen
    assert app.store.task_acked(tid) or any(
        "resumed" in (r["title"] or "").lower()
        for r in app.store.db.execute("SELECT title FROM tasks")), seen
