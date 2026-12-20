"""A message to himself is a reply, not a send (#356).

He said "message me to say stand up and stretch" and the app raised a consent
card: "Send this to the owner on Telegram? exact words: > stand up and stretch",
asking him to approve a message to the person asking, into the chat he is
typing in. Nothing leaves the chat, so it was never a safety problem. It is
the ceremony that teaches tapping Approve without reading, and every real
card depends on him reading.

Pinned here: his own name is said in the chat, once, with no card and no
ledger row, and the words are not eaten by the refusal; and a message to
anyone else still raises its card, so the fix cannot be "never ask".
"""
import asyncio

from solus import agent as ag
from solus import people, tools
from test_core import make_app

PEOPLE_ON = sorted(tools.front_default_toolsets() | {"people"})
_ENABLE = {"tool_calls": [("use_toolsets", {"enable": PEOPLE_ON})]}


def _person(app, name, chat_id=None):
    pid = people.ensure(app.store, name)
    if chat_id is not None:
        app.store.db.execute("UPDATE people SET tg_chat_id = ? WHERE id = ?",
                             (chat_id, pid))
        app.store.db.commit()
    return pid


def _cards(app):
    return [b for k, b in app.tg.sent if k == "text" and "exact words" in b]


def _turn(app, said, answer=None):
    """His message through the front door, with his tap if a card appears."""
    async def go():
        t = asyncio.create_task(app.handle({"text": said, "message_id": 1}))
        for _ in range(400):
            if app.pending_approvals or t.done():
                break
            await asyncio.sleep(0.02)
        if app.pending_approvals and answer:
            cid = next(iter(app.pending_approvals))
            await app.handle({"callback_id": "cb1",
                              "data": f"{answer}:{cid}", "message_id": 99})
        await asyncio.wait_for(t, timeout=30)
        await asyncio.sleep(0.1)
    asyncio.run(go())


def _rows(app):
    return app.store.db.execute("SELECT COUNT(*) FROM outbound").fetchone()[0]


def test_his_own_name_is_said_here_and_never_put_on_a_card(tmp_path):
    """His exact words, through the real path: no card, and they reach him
    once. A refusal that ate them would be worse than the card was."""
    app, srv = make_app(tmp_path, {"front": [
        _ENABLE,
        {"tool_calls": [("send_person", {"name": "tester",
                                         "words": "stand up and stretch"})]},
        {"content": "Done."},
    ]})
    try:
        _person(app, "tester", app.tg.chat_id)
        _turn(app, "message me to say stand up and stretch")
        assert not app.pending_approvals, "a card was left open"
        assert _cards(app) == [], _cards(app)
        # THE PROPERTY IS "THE WORDS APPEAR ONCE", so the assertion counts
        # occurrences across every message, not messages: two copies inside
        # one reply is the defect, and a count of messages cannot see it.
        sent = [b for k, b in app.tg.sent]
        assert sum(b.count("stand up and stretch") for b in sent) == 1, sent
        # nothing was sent to a person, so there is nothing to record
        assert app.tg.outbound == []
        assert _rows(app) == 0
    finally:
        srv.stop()


def test_a_message_to_anyone_else_still_asks_first(tmp_path):
    """The fix cannot be "never ask": a card for someone else is unchanged."""
    app, srv = make_app(tmp_path, {"front": [
        _ENABLE,
        {"tool_calls": [("send_person", {"name": "Priya",
                                         "words": "stand up and stretch"})]},
        {"content": "Sent."},
    ]})
    try:
        _person(app, "Priya", 555001)
        _turn(app, "tell Priya to stand up and stretch", answer="ap")
        cards = _cards(app)
        assert cards, "no card for a message to someone else"
        assert cards[0].startswith("Send this to Priya on Telegram?")
        assert app.tg.outbound == [(555001, "stand up and stretch")]
    finally:
        srv.stop()


def test_the_tool_says_so_in_its_own_words_too(tmp_path):
    """Called straight, so the sentence the model reads is pinned: it says
    the words are already said and tells the model not to repeat them."""
    app, srv = make_app(tmp_path, {"front": []})
    try:
        _person(app, "tester", app.tg.chat_id)
        ctx = tools.ToolContext(app.cfg, app.store)
        ctx.is_worker = False
        ctx.enabled_toolsets = set(PEOPLE_ON)

        async def go():
            tok = ag._TURN_TEXT.set("")
            try:
                return await tools.run_tool(
                    "send_person",
                    {"name": "tester", "words": "stand up and stretch"},
                    ctx, app)
            finally:
                ag._TURN_TEXT.reset(tok)
        got = asyncio.run(asyncio.wait_for(go(), timeout=20))
        assert got.startswith("said:"), got
        assert "do not repeat" in got.lower(), got
        assert _cards(app) == []
        assert _rows(app) == 0
    finally:
        srv.stop()


def test_when_the_say_fails_the_words_still_reach_him(tmp_path):
    """The refusal must not eat the message (#357 review).

    With the line failing to go out, the must-say guard appends its own
    sentence to the reply. That sentence used to be "The message to the owner
    was not sent" - the failure without the content, so his words were gone
    unless the model happened to repeat the tool result.
    """
    app, srv = make_app(tmp_path, {"front": [
        _ENABLE,
        {"tool_calls": [("send_person", {"name": "tester",
                                         "words": "stand up and stretch"})]},
        {"content": "Done."},
    ]})
    real_say = app._say
    refused = {"n": 0}

    async def say(text, *a, **k):
        # the line fails once; the reply still goes out
        if "stand up and stretch" in str(text):
            refused["n"] += 1
            if refused["n"] == 1:
                raise RuntimeError("the chat refused the line")
        return await real_say(text, *a, **k)
    try:
        app._say = say
        _person(app, "tester", app.tg.chat_id)
        _turn(app, "message me to say stand up and stretch")
        assert _cards(app) == []
        sent = [b for k, b in app.tg.sent]
        assert sum(b.count("stand up and stretch") for b in sent) == 1, sent
        assert _rows(app) == 0
    finally:
        srv.stop()


def test_a_reply_that_echoes_the_words_does_not_get_a_second_copy(tmp_path):
    """The duplicate (#357 review): a model that answers with the words
    admits nothing, so the guard used to append them again - "stand up and
    stretch That did not go out, so here it is: stand up and stretch"."""
    app, srv = make_app(tmp_path, {"front": [
        _ENABLE,
        {"tool_calls": [("send_person", {"name": "tester",
                                         "words": "stand up and stretch"})]},
        {"content": "stand up and stretch"},
    ]})
    real_say = app._say
    refused = {"n": 0}

    async def say(text, *a, **k):
        # the line fails once; the reply still goes out
        if "stand up and stretch" in str(text):
            refused["n"] += 1
            if refused["n"] == 1:
                raise RuntimeError("the chat refused the line")
        return await real_say(text, *a, **k)
    try:
        app._say = say
        _person(app, "tester", app.tg.chat_id)
        _turn(app, "message me to say stand up and stretch")
        sent = [b for k, b in app.tg.sent]
        assert sum(b.count("stand up and stretch") for b in sent) == 1, sent
    finally:
        srv.stop()


def test_a_second_allowed_whatsapp_number_is_not_him(tmp_path):
    """WhatsApp identity is the number on the allowlist, not the last writer
    (#357 review). With two allowed numbers, `to` is whoever wrote last, so
    a send to them would have been read as a message to himself."""
    from types import SimpleNamespace
    from solus import outbound as ob

    app, srv = make_app(tmp_path, {"front": []})
    try:
        # one allowed number: that is him, whichever way the list is ordered
        app.wa = SimpleNamespace(
            to="919999900000",
            creds=SimpleNamespace(allowed=["919999900043"]))
        assert ob.is_him(app, "whatsapp", {"wa_phone": "919999900043"})
        # two allowed numbers: nothing here can say which is him, and doubt
        # is a no - a card for him costs one tap, a wrong yes puts someone
        # else's message in his chat
        app.wa = SimpleNamespace(
            to="919999900000",
            creds=SimpleNamespace(allowed=["919999900043", "919999900000"]))
        assert not ob.is_him(app, "whatsapp", {"wa_phone": "919999900043"})
        assert not ob.is_him(app, "whatsapp", {"wa_phone": "919999900000"}), (
            "the number that last wrote is not the owner")
        assert not ob.is_him(app, "whatsapp", {"wa_phone": ""})
    finally:
        srv.stop()


def test_a_long_message_is_carried_whole_when_the_say_fails(tmp_path):
    """No slice on the words (#359 review).

    The failure line used to carry words[:400], so a long message arrived
    cut mid-word with nothing saying it had been cut - the same "here it is,
    but not all of it" the excerpt card was fixed to avoid.
    """
    words = ("the parking permit is under the mat and the boiler man comes "
             "between nine and eleven. " * 12).strip()
    assert len(words) > 400
    app, srv = make_app(tmp_path, {"front": [
        _ENABLE,
        {"tool_calls": [("send_person", {"name": "tester",
                                         "words": words})]},
        {"content": "Done."},
    ]})
    real_say = app._say
    refused = {"n": 0}

    async def say(text, *a, **k):
        if words[:40] in str(text):
            refused["n"] += 1
            if refused["n"] == 1:
                raise RuntimeError("the chat refused the line")
        return await real_say(text, *a, **k)
    try:
        app._say = say
        _person(app, "tester", app.tg.chat_id)
        _turn(app, "message me the gate instructions")
        sent = [b for k, b in app.tg.sent]
        assert sum(b.count(words) for b in sent) == 1, [len(b) for b in sent]
    finally:
        srv.stop()
