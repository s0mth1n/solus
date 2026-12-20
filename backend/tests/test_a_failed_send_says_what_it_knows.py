"""A failed send says what the transport knows, including that it does not know.

#245: send_person answered every failure with "Nothing was sent. Tell him, and
say retry if he wants it tried again." A read timeout after a chunk was
accepted is not that. The first part is at the other end, so the sentence is an
instruction to send it again and the person gets it twice - the duplicate the
transport's own duplicate-risk mark exists to prevent. The transport already
computes the doubt (telegram.may_have_landed) and writes it onto the delivery
row; the sentence was the one part of the path that had not read it.

The clean cases stay clean: a connection that never opened, and a bot that was
blocked, both provably left nothing behind and still say so.
"""
import asyncio

from solus import agent as ag
from solus import outbound as ob
from solus import outgoing as og
from solus import people, tools
from test_core import make_app, run

PEOPLE_ON = sorted(tools.front_default_toolsets() | {"people"})

# his live case (#331): a person on Telegram with a chat id
PRIYA = ("Priya", 555001)

WORDS = "The boiler man is coming between nine and eleven."


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": []})
    pid = people.ensure(app.store, PRIYA[0])
    app.store.db.execute("UPDATE people SET tg_chat_id = ? WHERE id = ?",
                         (PRIYA[1], pid))
    app.store.db.commit()
    return app, srv, pid


def _send(app, fail=None, words=WORDS):
    """The tool called straight, with his tap while it waits on the card."""
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.is_worker = False
    ctx.enabled_toolsets = set(PEOPLE_ON)

    async def go():
        async def call():
            tok = ag._TURN_TEXT.set("")
            try:
                return await tools.run_tool(
                    "send_person", {"name": PRIYA[0], "words": words}, ctx,
                    app)
            finally:
                ag._TURN_TEXT.reset(tok)

        t = asyncio.create_task(call())
        for _ in range(400):
            if app.pending_approvals or t.done():
                break
            await asyncio.sleep(0.02)
        if app.pending_approvals:
            cid = next(iter(app.pending_approvals))
            await app.handle({"callback_id": "cb1",
                              "data": f"ap:{cid}", "message_id": 99})
        return await asyncio.wait_for(t, timeout=30)
    return run(go())


def _failing(app, error, record=False):
    """A transport that fails, after accepting a chunk when record is true."""
    async def send_to(chat_id, text):
        if record:
            app.tg.outbound.append((chat_id, text))
        raise error
    app.tg.send_to = send_to


def test_a_timeout_after_a_chunk_says_part_of_it_may_be_there(tmp_path):
    app, srv, pid = _app(tmp_path)
    try:
        _failing(app, TimeoutError("read timed out"), record=True)
        res = _send(app)
        assert "may already be there" in res, res
        assert "Nothing was sent" not in res, res
        assert "retry" not in res.lower(), res
        assert app.tg.outbound, "the first chunk was accepted and not recorded"
        rows = app.store.outbound_for(pid)
        assert rows and rows[0]["status"] == "failed", rows
    finally:
        srv.stop()


def test_a_timeout_with_no_chunk_accepted_is_in_doubt_too(tmp_path):
    """The whole message may have landed: one chunk is the whole message when
    it fits, and the transport cannot say which side of the wire it stopped."""
    app, srv, pid = _app(tmp_path)
    try:
        _failing(app, TimeoutError("read timed out"))
        res = _send(app)
        assert "may already be there" in res, res
        assert "Nothing was sent" not in res, res
    finally:
        srv.stop()


def test_a_connection_that_never_opened_says_nothing_was_sent(tmp_path):
    app, srv, pid = _app(tmp_path)
    try:
        _failing(app, ConnectionError("connection refused"))
        res = _send(app)
        assert "Nothing was sent" in res, res
        assert "may already be there" not in res, res
    finally:
        srv.stop()


def test_a_blocked_bot_says_nothing_was_sent(tmp_path):
    """The platform answered, and the answer was no: nothing is at the other
    end, so the clean sentence is the true one."""
    app, srv, pid = _app(tmp_path)
    try:
        _failing(app, RuntimeError(
            '{"error_code": 403, "description": "Forbidden: bot was blocked '
            'by the user"}'))
        res = _send(app)
        assert "Nothing was sent" in res, res
        assert "may already be there" not in res, res
    finally:
        srv.stop()


def test_the_composer_is_the_one_place_the_sentence_is_written():
    """Both shapes come out of one function, so a third caller cannot invent
    a third sentence: the doubt is read from the transport, not restated."""
    doubt = ob.failed("Priya", "Telegram", "read timed out",
                      "ReadTimeout: read timed out")
    clean = ob.failed("Priya", "Telegram", "connection refused",
                      "ConnectError: connection refused")
    assert "may already be there" in doubt, doubt
    assert "Nothing was sent" not in doubt, doubt
    assert "Nothing was sent" in clean, clean
    assert "may already be there" not in clean, clean
    for said in (doubt, clean):
        assert said.startswith("error: could not send to Priya on Telegram: "), \
            said


def test_the_turn_end_line_does_not_contradict_the_tool():
    """The reply can end on this line instead of the tool's, and it used to
    say "was not sent" over the same failure the tool had just called a
    doubt (#245). One record, one reading, and the reading is the record's
    own field (#274) rather than a phrase inside text that gets cut."""
    said = og.failure_line("send_person", {"who": "Priya", "doubt": True})
    assert "may have gone" in said, said
    assert "was not sent" not in said, said
    said = og.failure_line("send_person", {"who": "Priya", "doubt": False})
    assert "was not sent" in said, said
    assert "may have gone" not in said, said


def test_a_long_error_still_says_the_message_may_have_gone(tmp_path):
    """The record keeps the first 200 characters (#274).

    With a long transport error the phrase that carries the doubt sits past
    that cut, so a reader that searched the stored text said "was not sent"
    over exactly the case this file exists for. The doubt travels as a field
    now, read off the whole sentence before the slice.
    """
    app, srv, pid = _app(tmp_path)
    try:
        long = ("read timed out while waiting for the provider to answer the "
                "send, trace " + "x" * 140)
        _failing(app, TimeoutError(long), record=True)
        res = _send(app)
        assert "may already be there" in res, res
        rec = app.__dict__["_tool_failures"]["send_person"]
        assert len(rec["why"]) <= 200, len(rec["why"])
        assert "may already be there" not in rec["why"], rec["why"]
        said = og.failure_line("send_person", rec)
        assert "may have gone" in said, said
        assert "was not sent" not in said, said
    finally:
        srv.stop()
