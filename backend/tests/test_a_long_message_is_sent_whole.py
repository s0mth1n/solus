"""A message too long for one card is still a message he can send (#331).

The card quotes the exact words, so a message longer than the card's own
limit had no card at all: no card, no send, no ledger row, and a tool result
that said "the card could not be shown (3925)" - a character count with no
noun, no limit and no next step. The transport could always carry it:
send_to splits a long message into chunks and the ledger writes one row for
the whole message. Only the consent surface could not show it.

Pinned here: the card for a long message shows the start of it, says how many
characters there are in all and how many messages they go as, and says that
approving sends all of it. The whole message is what leaves - never the
excerpt - in the transport's own chunks, with one ledger row. A message past
what the transport will carry is refused with the file route rather than a
number, and a card that cannot be shown at all says so in words.
"""
import asyncio

from stick import agent as ag
from stick import outbound as ob
from stick import people, tools
from stick import telegram as T
from test_core import make_app, run

PEOPLE_ON = sorted(tools.front_default_toolsets() | {"people"})

# His live case (#331): Priya on Telegram, tg_chat_id 555001.
PRIYA = ("Priya", 555001)

BASE = ("The boiler man is coming between nine and eleven, so the gate has to "
        "stay unlocked and the dog is in the back room. ")


def _words(n: int) -> str:
    """A message of exactly n characters that reads like something he wrote."""
    s = (BASE * (n // len(BASE) + 1))[:n]
    return s[:-1] + "." if s.endswith(" ") else s


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": []})
    pid = people.ensure(app.store, PRIYA[0])
    app.store.db.execute("UPDATE people SET tg_chat_id = ? WHERE id = ?",
                         (PRIYA[1], pid))
    app.store.db.commit()
    return app, srv, pid


def _send(app, words, answer="ap"):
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
        shown = [b for k, b in app.tg.sent if k == "text" and "exact words" in b]
        if app.pending_approvals and answer:
            cid = next(iter(app.pending_approvals))
            await app.handle({"callback_id": "cb1",
                              "data": f"{answer}:{cid}", "message_id": 99})
        res = await asyncio.wait_for(t, timeout=30)
        await asyncio.sleep(0.05)
        return res, (shown[0] if shown else "")
    return run(go())


def test_a_long_message_gets_a_card_and_is_sent_whole(tmp_path):
    """6,239 characters: the card quotes the start, and the whole message goes.

    The excerpt is the one thing this must never send: his words are the
    message, and a fix that sent what the card showed would pass a careless
    test and lose the rest of them.
    """
    app, srv, pid = _app(tmp_path)
    try:
        words = _words(6239)
        assert len(words) == 6239
        res, card = _send(app, words)
        assert card, "no card was shown for a message the transport can carry"
        assert "start of them" in card, card[:400]
        assert "6,239 characters" in card, card[-400:]
        assert "2 messages" in card, card[-400:]
        assert "not only the part shown" in card, card[-400:]
        # the excerpt is not the message
        assert words not in card
        assert len(card) <= ag.Stick.APPROVAL_MAX, len(card)
        assert str(res).startswith("Sent to Priya on Telegram"), res
        # and what left is every one of his characters, once
        assert app.tg.outbound == [(PRIYA[1], words)], app.tg.outbound
        rows = app.store.outbound_for(pid)
        assert len(rows) == 1, rows
        assert rows[0]["status"] == "sent", rows
        assert rows[0]["words"] == words
    finally:
        srv.stop()


def test_the_boundary_between_a_full_card_and_an_excerpt(tmp_path):
    """The real number, measured on the live case, not assumed.

    A card holds APPROVAL_MAX (4,000) characters. For Priya on Telegram the
    fixed part is 111 characters: "Send this to Priya on Telegram?", the
    "exact words:" line, one "> " prefix and the "I ask about this one every
    time" note. So 3,889 characters is exactly 4,000 and still one whole card,
    and 3,890 is the first message that has to be excerpted.
    """
    app, srv, pid = _app(tmp_path)
    try:
        whole = _words(3889)
        res, card = _send(app, whole)
        assert len(card) == ag.Stick.APPROVAL_MAX, len(card)
        assert "start of them" not in card
        assert whole in card, "a message that fits must be shown in full"
        assert app.tg.outbound == [(PRIYA[1], whole)]
    finally:
        srv.stop()

    app, srv, pid = _app(tmp_path / "over")
    try:
        over = _words(3890)
        res, card = _send(app, over)
        assert card, "one character over must still get a card"
        assert "start of them" in card
        assert "3,890 characters" in card
        assert "sent as one message" in card
        assert app.tg.outbound == [(PRIYA[1], over)]
        assert len(app.store.outbound_for(pid)) == 1
    finally:
        srv.stop()


def test_the_card_counts_the_messages_the_transport_really_sends(tmp_path):
    """What the card promises is what send_to does.

    A card that says "2 messages" over a transport that sends three is a
    number he cannot check, which is the whole complaint in #331.
    """
    words = _words(6239)
    assert ob.messages_for("telegram", words) == (2, T.MAX_CHUNKS)
    # THE COUNT COMES FROM THE TRANSPORT THAT WILL CARRY IT, on every channel
    # with a send path. WhatsApp splits this same message in two at its own
    # limit (whatsapp.TEXT_LIMIT); a card that said "one message" there would
    # be the same unaccountable figure on the other channel (#337 review).
    from stick import whatsapp as W
    from stick.msgshape import split as _shape_split
    assert ob.messages_for("whatsapp", words) == (
        len(_shape_split(words, W.TEXT_LIMIT)),
        len(_shape_split(words, W.TEXT_LIMIT)))
    assert ob.messages_for("whatsapp", words)[0] > 1, (
        "WhatsApp carries this in more than one message; the card said one")

    app, srv, pid = _app(tmp_path)
    try:
        tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
        tg.chat_id = 1
        calls = []

        async def post(method, **kw):
            calls.append(kw["json"]["text"])
            return {"message_id": 4}
        tg._post = post
        run(tg.send_to(PRIYA[1], words))
        assert len(calls) == 2, [len(c) for c in calls]
        assert all(len(c) <= 4000 for c in calls), [len(c) for c in calls]
        # THE PIECES ARE THE MESSAGE (#338 follow-up): this used to compare
        # with whitespace dropped, which is exactly the weakness that let a
        # lost space at the boundary through. No character may be lost or
        # doubled at a cut.
        assert "".join(calls) == words, "the pieces are not the message"
    finally:
        srv.stop()


def test_a_message_past_the_transport_offers_the_file_route(tmp_path):
    """Past MAX_CHUNKS messages the tail would be dropped in silence, so it is
    refused - with the file route, not with a count."""
    app, srv, pid = _app(tmp_path)
    try:
        words = _words(200_000)
        res, card = _send(app, words, answer="")
        assert not card, "no card for a message the transport will not carry"
        assert "error" in res, res
        assert "file" in res, res
        assert "200,000" in res, res
        assert app.tg.outbound == []
        assert app.store.outbound_for(pid) == []
    finally:
        srv.stop()


def test_a_card_that_cannot_be_shown_says_why_and_what_to_do(tmp_path):
    """The bare number is gone: the sentence names the thing, the limit and
    the way out."""
    app, srv, pid = _app(tmp_path)
    try:
        async def ask():
            return await app._ask_approval(1, "x" * 5000, "", kind="command")
        try:
            run(ask())
            assert False, "a card over the limit must refuse"
        except ag.ApprovalTooLong as e:
            said = str(e)
        assert "too long to approve" in said, said
        assert "5,000" in said, said
        assert "4,000" in said, said
        assert "file" in said, said
    finally:
        srv.stop()
