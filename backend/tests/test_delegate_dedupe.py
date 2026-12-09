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
