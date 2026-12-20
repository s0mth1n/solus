"""A failed send says what happened out there, not what Python called it.

Issue #93, measured live on Telegram at aa87d2c0 and unchanged at 4a00f491: a
person on record whose Telegram chat id is not a number ("not-a-chat", which
is what a bad record or a bad import looks like) made int(address) raise, and
the tool result the model was told to relay was

    error: could not send to Priya on Telegram: invalid literal for int()
    with base 10: 'not-a-chat'. Nothing was sent. ...

A model doing what it is told puts that in his chat, and "invalid literal for
int() with base 10" reads as the product breaking rather than the send
failing - it names nothing he can act on. The ledger row was already right
(`failed`, with the exception's own class and text), so this is not a new
fact, it is a new sentence: the reason he reads names what is wrong in the
world, and the class and text stay in the ledger row and the trace, where a
reader who wants them looks (VISION, "a refusal or a report about a condition
is composed from the value that was tested, never from an argument name or
the exception type that happened to be nearby").

Every case below is one the channel can name. The one it cannot is admitted
rather than repeated: an unrecognised failure is not a sentence anybody can
act on either, and the ledger still has it.
"""
import asyncio

from solus import agent as ag
from solus import outbound, people, tools
from test_core import make_app

# send_person sits in the "people" group, which is off on the front block, so
# a turn that sends asks for the group first (see test_outbound.py).
PEOPLE_ON = sorted(tools.front_default_toolsets() | {"people"})
_ENABLE = {"tool_calls": [("use_toolsets", {"enable": PEOPLE_ON})]}


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def _app(tmp_path, send_to=None):
    app, srv = make_app(tmp_path, {"front": [_ENABLE, {"content": "ok"}]})
    if send_to is not None:
        app.tg.send_to = send_to
    return app, srv


def _person(app, name, chat_id):
    pid = people.ensure(app.store, name)
    app.store.db.execute("UPDATE people SET tg_chat_id = ? WHERE id = ?",
                         (chat_id, pid))
    app.store.db.commit()
    return pid


def _send(app, **args):
    """The tool called straight, with his tap while it waits on the card."""
    async def go():
        ctx = tools.ToolContext(app.cfg, app.store)
        ctx.is_worker = False
        ctx.enabled_toolsets = set(PEOPLE_ON)

        async def call():
            tok = ag._TURN_TEXT.set("")
            try:
                return await tools.run_tool("send_person", args, ctx, app)
            finally:
                ag._TURN_TEXT.reset(tok)
        t = asyncio.create_task(call())
        for _ in range(400):
            if app.pending_approvals or t.done():
                break
            await asyncio.sleep(0.02)
        if app.pending_approvals:
            cid = next(iter(app.pending_approvals))
            await app.handle({"callback_id": "cb1", "data": f"ap:{cid}",
                              "message_id": 99})
        return await asyncio.wait_for(t, timeout=30)
    return _run(go())


def _refused(got: str, *python: str) -> None:
    """The sentence names the world and never the interpreter."""
    for word in ("invalid literal", "ValueError", "TypeError", "int()",
                 "Traceback") + python:
        assert word not in got, got
    assert "Nothing was sent" in got, got


def test_a_chat_id_that_is_not_a_number_is_said_as_the_record(tmp_path):
    app, srv = _app(tmp_path)
    pid = _person(app, "Priya", "not-a-chat")
    got = _send(app, name="Priya", words="I'll be 10 minutes late.")
    assert got.startswith("error: could not send to Priya on Telegram"), got
    assert "the chat id on their record is not a number" in got, got
    _refused(got)
    # the row keeps the class and the text, exactly as the failure happened
    row = app.store.outbound_last(pid)
    assert row["status"] == "failed", row
    assert row["error"] == ("ValueError: invalid literal for int() with base "
                            "10: 'not-a-chat'"), row["error"]
    srv.stop()


def test_a_chat_telegram_does_not_know_is_said_as_that_chat(tmp_path):
    async def send_to(chat_id, text):
        raise RuntimeError(
            "telegram sendMessage failed: {'ok': False, 'error_code': 400, "
            "'description': 'Bad Request: chat not found'}")
    app, srv = _app(tmp_path, send_to)
    pid = _person(app, "Priya", 5550123)
    got = _send(app, name="Priya", words="Running late.")
    assert "Telegram does not know that chat" in got, got
    _refused(got, "sendMessage", "error_code", "chat not found")
    assert "chat not found" in app.store.outbound_last(pid)["error"]
    srv.stop()


def test_a_blocked_bot_is_said_as_blocked(tmp_path):
    async def send_to(chat_id, text):
        raise RuntimeError(
            "telegram sendMessage failed: {'ok': False, 'error_code': 403, "
            "'description': 'Forbidden: bot was blocked by the user'}")
    app, srv = _app(tmp_path, send_to)
    pid = _person(app, "Priya", 5550123)
    got = _send(app, name="Priya", words="Running late.")
    assert "they have blocked the bot" in got, got
    _refused(got, "Forbidden", "sendMessage")
    assert "blocked by the user" in app.store.outbound_last(pid)["error"]
    srv.stop()


def test_a_failure_the_channel_cannot_name_is_not_repeated(tmp_path):
    """An unrecognised failure is admitted, not quoted: "gizmo 0x2f died" is
    no more his sentence than a ValueError is, and the row still has it."""
    async def send_to(chat_id, text):
        raise RuntimeError("gizmo 0x2f died")
    app, srv = _app(tmp_path, send_to)
    pid = _person(app, "Priya", 5550123)
    got = _send(app, name="Priya", words="Running late.")
    assert "does not recognise" in got, got
    _refused(got, "gizmo", "RuntimeError")
    assert "gizmo 0x2f died" in app.store.outbound_last(pid)["error"]
    srv.stop()


def test_the_trace_keeps_the_class_and_the_text(tmp_path):
    """The sentence is his; the trace is the record, and it is not trimmed to
    what he can read."""
    app, srv = _app(tmp_path)
    _person(app, "Priya", "not-a-chat")
    _send(app, name="Priya", words="I'll be 10 minutes late.")
    with open(app._log_path, encoding="utf-8") as f:
        log = f.read()
    assert "send_failed" in log, log[-800:]
    assert "ValueError" in log, log[-800:]
    assert "invalid literal" in log, log[-800:]
    srv.stop()


def test_a_channel_that_raises_past_its_own_words_still_gets_a_sentence():
    """The backstop: a channel added later that raises raw does not hand the
    model its exception either."""
    def boom(app, address, words):
        raise OSError("disk on fire")
    outbound.register("pigeon", "Pigeon", lambda person: "12", boom,
                      why_not="no pigeon on their record")
    try:
        try:
            _run(outbound.deliver(None, "pigeon", "12", "hello"))
        except outbound.SendFailed as e:
            said = str(e)
            assert "Pigeon" in said, said
            assert "disk on fire" not in said, said
            assert "disk on fire" in outbound.raw_failure(e), outbound.raw_failure(e)
        else:
            raise AssertionError("a failed send did not raise")
    finally:
        outbound.CHANNELS.pop("pigeon", None)
