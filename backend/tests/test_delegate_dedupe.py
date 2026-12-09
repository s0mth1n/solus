"""Delegate dedupe folds only a repeated ask. Two parallel jobs from one
message - even with the same output filename - stay two tasks, and a
model double-call still returns the first task."""
import sys, os

sys.path.insert(0, os.path.dirname(__file__))
import asyncio

from test_core import make_app, run  # noqa: E402
from test_pdf_gate import _drain, _texts  # noqa: E402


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
            await app.handle({"text": "remind me about tablecraft on "
                                      "friday", "message_id": 1})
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
    for w in ("6", "at 6"):
        assert _parse_when(w, "Asia/Calcutta") is None, w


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
                              "message_id": 1})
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
                              "message_id": 1})
            for _ in range(400):
                if _texts(app):
                    break
                await asyncio.sleep(0.05)
            await app.handle({"text": "cancel that watch",
                              "message_id": 2})
            for _ in range(400):
                if any("stopped watching" in t.lower()
                       for t in _texts(app)):
                    return
                await asyncio.sleep(0.05)
        finally:
            delivery.cancel()

    run(asyncio.wait_for(go(), timeout=60))
    srv.stop()
    out = " ".join(_texts(app))
    assert "Watching: https://example.com/prices" in out
    assert "Nothing" not in out
    assert "Stopped watching" in out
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
    out = run(tools.run_tool("pdf", {"title": "Desks", "body": "## hi", "filename": "desks.pdf"},
                             ctx))
    assert "does not ask for a pdf" in out
    tid2 = app.store.task_create("pdf guide to standing desks",
                              "Make me a pdf guide to standing desks.")
    ctx.task_id = tid2
    out2 = run(tools.run_tool("pdf", {"title": "Desks", "body": "## hi", "filename": "desks.pdf"},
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
                              "message_id": 1})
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
