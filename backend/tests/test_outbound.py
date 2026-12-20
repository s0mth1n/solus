"""Sending something to another person, through the real front door.

The card comes first with the recipient and the channel named, nothing leaves
without his tap, the words are his, a name it cannot resolve is a question,
every attempt lands in the ledger, and a failure never reads as sent.
"""
import asyncio

from solus import agent as ag
from solus import people, tools
from test_core import make_app


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


# person, send_person, group_digest, group_memory and group_state sit in
# the "people" group, which is off on the front block: five names he uses a
# few times a day are not worth their bytes and slots on every turn, so a
# turn that sends asks for the group first, exactly as the front prompt's
# Capabilities line tells it to. Every test here that sends starts with that
# one use_toolsets call; without it the send is refused and no card is ever
# built, so the test would be measuring the group, not the send.
PEOPLE_ON = sorted(tools.front_default_toolsets() | {"people"})
_ENABLE = {"tool_calls": [("use_toolsets", {"enable": PEOPLE_ON})]}


def _app(tmp_path, script):
    app, srv = make_app(tmp_path, {"front": [_ENABLE] + list(script)})
    return app, srv


def _person(app, name, chat_id=None):
    pid = people.ensure(app.store, name)
    if chat_id is not None:
        app.store.db.execute("UPDATE people SET tg_chat_id = ? WHERE id = ?",
                             (chat_id, pid))
        app.store.db.commit()
    return pid


def _cards(app):
    return [b for k, b in app.tg.sent if k == "text" and "exact words:" in b]


def _tap(app, cid, answer="ap"):
    return app.handle({"callback_id": "cb1", "data": f"{answer}:{cid}",
                       "message_id": 99})


def _turn(app, said, answer="ap"):
    """His message through the front door, the card, his tap, the turn done.

    One coroutine: the handle task and the tap must share a loop.
    """
    async def go():
        t = asyncio.create_task(
            app.handle({"text": said, "message_id": 1}))
        for _ in range(400):
            if app.pending_approvals or t.done():
                break
            await asyncio.sleep(0.02)
        cards = _cards(app)
        before = list(app.tg.outbound)     # what went out before the tap
        if app.pending_approvals and answer:
            cid = next(iter(app.pending_approvals))
            await app.handle({"callback_id": "cb1",
                              "data": f"{answer}:{cid}", "message_id": 99})
        await asyncio.wait_for(t, timeout=30)
        await asyncio.sleep(0.1)
        return cards, before
    return _run(go())


def _tool_turn(app, answer="ap", **args):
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
        if app.pending_approvals and answer:
            cid = next(iter(app.pending_approvals))
            await app.handle({"callback_id": "cb1",
                              "data": f"{answer}:{cid}", "message_id": 99})
        return await asyncio.wait_for(t, timeout=30)
    return _run(go())


def _tool(app, **args):
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.is_worker = False
    ctx.enabled_toolsets = set(PEOPLE_ON)

    async def go():
        tok = ag._TURN_TEXT.set("")
        try:
            return await tools.run_tool("send_person", args, ctx, app)
        finally:
            ag._TURN_TEXT.reset(tok)
    return _run(go())


SCRIPT = [
    {"tool_calls": [("send_person", {
        "name": "Suresh",
        "words": "Running late, I'll be there by 8. Sorry."})]},
    {"content": "Sent."},
]


def test_the_card_names_the_recipient_and_nothing_goes_before_the_tap(tmp_path):
    app, srv = _app(tmp_path, list(SCRIPT))
    _person(app, "Suresh", 5550123)
    cards, before = _turn(app, "Tell Suresh I'll be late")
    card = cards[0]
    assert card.startswith("Send this to Suresh on Telegram?")
    assert "> Running late, I'll be there by 8. Sorry." in card
    assert before == []                   # nothing out before the tap
    assert app.tg.outbound == [(5550123, "Running late, I'll be there by 8. "
                                         "Sorry.")]
    srv.stop()


def test_a_no_on_the_card_sends_nothing_and_says_so(tmp_path):
    app, srv = _app(tmp_path, list(SCRIPT))
    pid = _person(app, "Suresh", 5550123)
    _turn(app, "Tell Suresh I'll be late", answer="deny")
    assert app.tg.outbound == []
    assert app.store.outbound_last(pid)["status"] == "denied"
    assert not [r for r in app.store.outbound_for(pid) if r["status"] == "sent"]
    srv.stop()


def test_the_words_are_his_and_anything_added_is_on_the_card(tmp_path):
    app, srv = _app(tmp_path, [
        {"tool_calls": [("send_person", {
            "name": "Suresh",
            "words": "Running late, I'll be there by 8. Sorry.",
            "added": "'Sorry.' - he did not say sorry"})]},
        {"content": "Sent."},
    ])
    _person(app, "Suresh", 5550123)
    cards, _ = _turn(app, "Tell Suresh I'll be late")
    card = cards[0]
    assert card.startswith("Send this to Suresh on Telegram? I added: "
                           "'Sorry.' - he did not say sorry")
    assert app.tg.outbound[0][1] == "Running late, I'll be there by 8. Sorry."
    srv.stop()


def test_an_unknown_person_is_not_invented_and_no_card_is_shown(tmp_path):
    app, srv = _app(tmp_path, [
        {"tool_calls": [("send_person", {"name": "Vikram",
                                         "words": "hello"})]},
        {"content": "Who is Vikram?"},
    ])
    cards, before = _turn(app, "Tell Vikram I'll be late", answer=None)
    assert cards == []
    assert app.tg.outbound == []
    assert app.store.db.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 0
    srv.stop()


def test_a_name_that_matches_two_people_is_a_question(tmp_path):
    app, srv = _app(tmp_path, [{"content": "Which Suresh?"}])
    _person(app, "Suresh Kumar", 111)
    _person(app, "Suresh Patel", 222)
    got = _tool(app, name="Suresh", words="hello")
    assert got.startswith("error: which one: Suresh Kumar, Suresh Patel")
    assert "Nothing was sent" in got
    assert app.tg.outbound == []
    assert app.store.db.execute(
        "SELECT COUNT(*) FROM outbound").fetchone()[0] == 0
    srv.stop()


def test_no_channel_says_so_before_any_card(tmp_path):
    app, srv = _app(tmp_path, list(SCRIPT))
    _person(app, "Suresh")                    # no telegram chat id
    got = _tool(app, name="Suresh", words="hello")
    assert got.startswith("error: I have no way to reach Suresh: no Telegram "
                          "chat on their record")
    assert "Nothing was sent and no card was shown" in got
    assert _cards(app) == []
    assert app.tg.outbound == []
    srv.stop()


def test_a_failed_send_says_why_and_a_retry_goes_out(tmp_path):
    app, srv = _app(tmp_path, [{"content": "ok"}])
    pid = _person(app, "Suresh", 5550123)

    async def boom(chat_id, text):
        raise RuntimeError("telegram sendMessage failed: chat not found")
    good = app.tg.send_to
    app.tg.send_to = boom
    got = _tool_turn(app, name="Suresh", words="Running late.")
    assert got.startswith("error: could not send to Suresh on Telegram")
    assert "chat not found" in got
    assert "Nothing was sent" in got
    assert "retry" in got
    row = app.store.outbound_last(pid)
    assert row["status"] == "failed" and "chat not found" in row["error"]
    assert not [r for r in app.store.outbound_for(pid) if r["status"] == "sent"]
    # the retry: the same call again, once the channel works
    app.tg.send_to = good
    got = _tool_turn(app, name="Suresh", words="Running late.")
    assert got.startswith("Sent to Suresh on Telegram:")
    assert app.tg.outbound == [(5550123, "Running late.")]
    assert [r["status"] for r in app.store.outbound_for(pid)][:2] == \
        ["sent", "failed"]
    srv.stop()


def test_a_chat_id_that_is_not_a_number_says_so_in_his_terms(tmp_path):
    """A bad record is not a traceback in his ear (20 Dec, #317).

    The chat id is stored as a word, the transport cannot parse it, and the
    parse error's own text - "invalid literal for int() with base 10" - is
    what a model relaying the tool result would put in his chat. What he
    reads names the field that is wrong; the parser's words stay in the
    ledger row, where a reader who wants them can look."""
    app, srv = _app(tmp_path, [{"content": "ok"}])
    pid = _person(app, "Priya", "not-a-chat")
    got = _tool_turn(app, name="Priya", words="I'll be 10 minutes late")
    assert got.startswith("error: could not send to Priya on Telegram"), got
    assert "is not a Telegram chat id" in got, got
    assert "invalid literal" not in got, got
    assert "ValueError" not in got, got
    assert "Nothing was sent" in got, got
    row = app.store.outbound_last(pid)
    assert row["status"] == "failed", row
    assert "invalid literal for int() with base 10" in row["error"], row
    assert app.tg.outbound == []
    assert not [r for r in app.store.outbound_for(pid) if r["status"] == "sent"]
    srv.stop()


def test_the_send_is_in_the_ledger_and_the_persons_record(tmp_path):
    app, srv = _app(tmp_path, list(SCRIPT))
    pid = _person(app, "Suresh", 5550123)
    _turn(app, "Tell Suresh I'll be late")
    row = app.store.outbound_last(pid)
    assert row["status"] == "sent"
    assert row["words"] == "Running late, I'll be there by 8. Sorry."
    assert row["channel"] == "telegram" and row["address"] == "5550123"
    ctx = tools.ToolContext(app.cfg, app.store)

    async def ask():
        tok = ag._TURN_TEXT.set("")
        try:
            return await tools.run_tool(
                "person", {"op": "ask", "name": "Suresh", "want": "tell"},
                ctx, app)
        finally:
            ag._TURN_TEXT.reset(tok)
    got = _run(ask())
    assert got.startswith("You told Suresh on ")
    assert "Running late, I'll be there by 8. Sorry." in got
    assert "(from delivery ledger)" in got
    srv.stop()


def test_a_background_task_cannot_send_as_him(tmp_path):
    app, srv = _app(tmp_path, [{"content": "ok"}])
    _person(app, "Suresh", 5550123)
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.is_worker = True

    async def go():
        return await tools.run_tool(
            "send_person", {"name": "Suresh", "words": "hello"}, ctx, app)
    got = _run(go())
    assert got.startswith("refused: sending to another person is his call")
    assert app.tg.outbound == []
    srv.stop()
