"""The delivery ledger says "sent", and nothing may read that as "heard".

Issue #94 is a note, not a defect report, and its claims were measured at
74856fa before anything here changed:

  * a successful send writes outbound.status = 'sent' with the transport's
    message id, and adds a 'sent' fact the person tool reads back as "you
    sent them: ... (from delivery ledger, ...)";
  * a refused send writes 'failed' with the error and adds no fact;
  * and there is no UPDATE outbound anywhere in the tree, so a row is written
    once and nothing later corrects it.

So the row is right about what it knows. What it cannot know: Telegram gives
a bot no delivery receipt. 'sent' means the API accepted the message; a
person who blocked the bot, who muted it, or who never opens Telegram still
reads as sent, and no later row will ever say otherwise.

What was missing was the note, in the place the next reader meets the column:
the outbound table's own comment in store.SCHEMA, and the docstrings of
outbound.ledger_add and outbound.deliver. These tests keep it there and pin
the facts it warns about, because the note is the whole of the fix: a "did
they get it" answer built on this column would be a confident wrong one, and
"did I tell Suresh" is the question he will actually ask.
"""
import asyncio

from solus import agent as ag
from solus import outbound, people, store as store_mod, tools
from test_core import make_app

PEOPLE_ON = sorted(tools.front_default_toolsets() | {"people"})
_ENABLE = {"tool_calls": [("use_toolsets", {"enable": PEOPLE_ON})]}


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def _app(tmp_path):
    return make_app(tmp_path, {"front": [_ENABLE, {"content": "ok"}]})


def _person(app, name, chat_id):
    pid = people.ensure(app.store, name)
    app.store.db.execute("UPDATE people SET tg_chat_id = ? WHERE id = ?",
                         (chat_id, pid))
    app.store.db.commit()
    return pid


def _send(app, **args):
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


def _person_tool(app, **args):
    ctx = tools.ToolContext(app.cfg, app.store)

    async def go():
        tok = ag._TURN_TEXT.set("")
        try:
            return await tools.run_tool("person", args, ctx, app)
        finally:
            ag._TURN_TEXT.reset(tok)
    return _run(go())


def test_the_outbound_table_says_what_sent_means():
    """The next reader of the column meets the note in the schema itself."""
    schema = store_mod.SCHEMA
    start = schema.index("CREATE TABLE IF NOT EXISTS outbound (")
    table = schema[start:schema.index(");", start)]
    assert "THE TRANSPORT ACCEPTED IT, NOT THAT THE PERSON HEARD" in table
    assert "no delivery receipt" in table
    assert "never updated" in table
    assert 'did they get it' in table


def test_ledger_add_and_deliver_carry_the_note():
    for fn in (outbound.ledger_add, outbound.deliver,
               store_mod.Store.outbound_add):
        doc = fn.__doc__ or ""
        assert "transport accepted it" in doc or "transport's word" in doc, (
            fn.__qualname__, doc)
        assert "delivery receipt" in doc, (fn.__qualname__, doc)


def test_a_sent_row_is_the_transports_word_and_reads_back_as_sent(tmp_path):
    app, srv = _app(tmp_path)
    pid = _person(app, "Suresh", 5550123)

    async def good(chat_id, text):
        return 4242
    app.tg.send_to = good
    _send(app, name="Suresh", words="I'll be 10 minutes late.")
    row = app.store.outbound_last(pid)
    # the row is the transport's own answer: its id, and no error
    assert row["status"] == "sent" and row["message_id"] == "4242", row
    assert row["error"] == "", row
    # and the person tool says "sent", never that they read it
    said = _person_tool(app, op="ask", name="Suresh")
    assert "you sent them" in said, said
    for claim in ("they read", "they heard", "read it", "got it", "opened"):
        assert claim not in said.lower(), said
    srv.stop()


def test_a_refused_send_writes_no_sent_fact(tmp_path):
    app, srv = _app(tmp_path)
    pid = _person(app, "Suresh", 5550123)

    async def bad(chat_id, text):
        raise RuntimeError("telegram sendMessage failed: chat not found")
    app.tg.send_to = bad
    _send(app, name="Suresh", words="Running late.")
    row = app.store.outbound_last(pid)
    assert row["status"] == "failed" and row["message_id"] == "", row
    assert row["error"], row
    assert not [f for f in people.facts(app.store, pid) if f["kind"] == "sent"]
    srv.stop()


def test_nothing_ever_corrects_an_outbound_row():
    """The other half of the note: a row is written once. An UPDATE added
    without revisiting the note would make "nothing later corrects it" false
    while the note still said it."""
    import pathlib
    root = pathlib.Path(outbound.__file__).parent
    offenders = []
    for path in sorted(root.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "UPDATE outbound" in text.upper():
            offenders.append(path.name)
    assert offenders == [], offenders
