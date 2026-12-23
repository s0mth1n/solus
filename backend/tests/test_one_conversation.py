"""One conversation, two doors (COMPARISON row 125).

He starts a thread on Telegram and carries it on WhatsApp: same conversation
id, same memory. A worker he started on one channel reports to the channel he
is on now, once. An approval card raised on one is answered on the other and
counts once. The ack/result/edit rules are the same on both. With WhatsApp off
(the default) nothing changes for Telegram.

Driven through the shared front door (`app.handle`) with the WhatsApp channel
wired to a fake Cloud API, so the transport is real and only the network is
fake.
"""

import asyncio
import json

from test_core import make_app, run
from test_whatsapp import FakeGraph, creds, http, sign, body_for, OWNER
from stick import whatsapp as wa


def wire(app, monkeypatch, graph):
    """Both doors on one agent: the agent's `tg` answers on the channel of
    the turn, and a WhatsApp turn is dispatched exactly as the webhook does."""
    ch = wa.WhatsApp(creds(), app.store, on_message=app.handle, port=0)
    tg = app.tg
    app.tg = wa.ChannelTG(tg, ch, default_of=app._channel_now)
    monkeypatch.setattr(wa, "GRAPH", f"http://127.0.0.1:{graph.port}")
    return ch, tg


def wa_msg(text, mid):
    return {"id": mid, "type": "text", "text": {"body": text},
            "timestamp": "1734300000"}


async def say_on_whatsapp(ch, text, mid):
    item = ch.item_for(wa_msg(text, mid), OWNER)
    await ch._dispatch(item)


def wa_texts(graph):
    out = []
    for call in graph.calls:
        if not call["path"].endswith("/messages"):
            continue
        body = json.loads(call["body"] or b"{}")
        if body.get("type") == "text":
            out.append(body["text"]["body"])
    return out


def front_prompts(srv):
    return [" ".join(str(m.get("content", ""))
                     for m in (r.get("messages") or []))
            for r in srv.requests]


def test_a_thread_started_on_telegram_continues_on_whatsapp(tmp_path,
                                                            monkeypatch):
    # A BARE "Noted." IS A CLAIM, NOT A REPLY (main 12-17): the light-turn
    # backstop reads it as "I saved that" (_LIGHT_SAVED matches it exactly)
    # and re-runs the turn with the tools in front of it, which ate this
    # script's second answer and left the WhatsApp turn with the wrong
    # reply. This test is about one conversation across two doors, so its
    # replies are answers rather than claims.
    # AN ANSWER PER QUESTION, NOT PER CALL (12-19). The product now answers
    # "my flight is at 6pm tomorrow" itself (the day-fact composer, no model
    # turn), so a list of two answers handed the Telegram turn's answer to the
    # WhatsApp question. Whether the first turn reaches the model is not what
    # this test is about; the model here answers the question it is asked.
    def front(body):
        users = [str(m.get("content", "")) for m in body.get("messages") or []
                 if m.get("role") == "user"]
        last = users[-1].lower() if users else ""
        if "what time is my flight" in last:
            return {"content": "Six pm."}
        return {"content": "Your flight is at 6pm tomorrow."}
    script = {"front": [front]}
    app, srv = make_app(tmp_path, script)
    graph = None

    async def go():
        nonlocal graph
        graph = await FakeGraph().start()
        ch, tg = wire(app, monkeypatch, graph)
        try:
            await app.handle({"text": "my flight is at 6pm tomorrow",
                              "message_id": 101})
            await say_on_whatsapp(ch, "what time is my flight?", "wamid.2")
        finally:
            await ch.close()
            await graph.stop()
        return tg

    tg = run(go())
    # the second turn, taken on WhatsApp, carries the Telegram turn's words
    second = front_prompts(srv)[-1]
    assert "my flight is at 6pm tomorrow" in second
    assert "what time is my flight?" in second
    # one conversation id, one memory: both messages in the same session
    rows = app.store.history("chat", 20)
    assert any("6pm tomorrow" in str(r["content"]) for r in rows)
    assert any("what time is my flight" in str(r["content"]) for r in rows)
    # and the answer went back out the door it was asked on
    assert wa_texts(graph) == ["Six pm."]
    # and the Telegram turn's own answer went out on Telegram, once - whether
    # the model wrote it or the day-fact composer did (it now says "Noted -
    # my flight is on <day> at 6pm."), it is that turn's answer and only that
    tg_texts = [t for k, t in tg.sent if k == "text"]
    assert len(tg_texts) == 1, tg_texts
    assert "6pm" in tg_texts[0] and "Six pm." not in tg_texts[0], tg_texts
    srv.stop()


def test_a_worker_result_goes_to_the_door_he_is_on_now(tmp_path, monkeypatch):
    script = {"front": [
        {"tool_calls": [("delegate_task", {"title": "Iceland population",
                                          "brief": "find it"})]},
        {"content": "On it."},
        {"content": "Nothing else to add."}],
        "worker": [{"content": "Iceland has about 390,000 people."}]}
    app, srv = make_app(tmp_path, script)
    graph = None

    async def go():
        nonlocal graph
        graph = await FakeGraph().start()
        ch, tg = wire(app, monkeypatch, graph)
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "population of iceland?", "message_id": 201})
            # he moves to WhatsApp while the worker runs
            await say_on_whatsapp(ch, "still working on that?", "wamid.3")
            for _ in range(400):
                if any("390,000" in t for t in wa_texts(graph)):
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.2)
            delivery.cancel()
        finally:
            await ch.close()
            await graph.stop()
        return tg

    tg = run(go())
    got = [t for t in wa_texts(graph) if "390,000" in t]
    assert len(got) == 1, wa_texts(graph)          # once, not twice
    assert not [t for k, t in tg.sent if "390,000" in t]
    srv.stop()


def test_an_approval_raised_on_one_door_is_answered_on_the_other(
        tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {})
    graph = None
    tid = None

    async def go():
        nonlocal graph, tid
        graph = await FakeGraph().start()
        ch, tg = wire(app, monkeypatch, graph)
        try:
            tid = app.store.task_create("clean logs", "delete the old logs")
            app.pending_approvals[tid] = {"answered": False, "label": "Request",
                                          "summary": "rm -f *.log",
                                          "action_key": None,
                                          "event": asyncio.Event()}
            for n, wamid in enumerate(("wamid.tap1", "wamid.tap2")):
                item = ch.item_for({"id": wamid, "type": "interactive",
                                    "interactive": {"type": "button_reply",
                                                    "button_reply": {
                                                        "id": f"ap:{tid}",
                                                        "title": "Approve"}}},
                                   OWNER)
                await ch._dispatch(item)
            await asyncio.sleep(0.1)
        finally:
            await ch.close()
            await graph.stop()
        return tg

    run(go())
    # one approval, one answer: the second tap cannot grant a second time and
    # adds no second approval line (this channel has no toast, and the card
    # already reads Approved)
    texts = wa_texts(graph)
    assert sum("Approved" in t for t in texts) == 1, texts
    assert app.pending_approvals[tid]["answered"] is True
    assert app.pending_approvals[tid]["granted"] is True
    srv.stop()


def test_an_edit_reaches_him_and_only_when_the_words_changed(tmp_path,
                                                             monkeypatch):
    app, srv = make_app(tmp_path, {})
    graph = None

    async def go():
        nonlocal graph
        graph = await FakeGraph().start()
        ch, _tg = wire(app, monkeypatch, graph)
        ch.to = OWNER
        try:
            mid = await ch.send("Researching.")
            assert mid
            await ch.edit_message(mid, "Researching.")       # same words
            await ch.edit_message(mid, "Found it: 390,000.")  # closed out
        finally:
            await ch.close()
            await graph.stop()

    run(go())
    texts = wa_texts(graph)
    assert texts == ["Researching.", "Found it: 390,000."], texts
    srv.stop()


def test_with_whatsapp_off_telegram_is_untouched(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "Pune."}]})
    try:
        assert getattr(app, "wa", None) is None
        assert type(app.tg).__name__ == "FakeTG"
        run(app.handle({"text": "where am i?", "message_id": 301}))
        assert [t for k, t in app.tg.sent if k == "text"] == ["Pune."]
    finally:
        srv.stop()


def test_the_webhook_lands_in_the_same_conversation(tmp_path, monkeypatch):
    """The wire itself: a signed POST from Meta, through the listener, into
    the turn that already holds what he said on Telegram."""
    # AN ANSWER, NOT A CLAIM (main 12-17): "Noted." reads as a memory
    # claim to the light-turn backstop, which re-runs the turn and eats
    # the script's next answer. This turn is not a light turn today, so
    # the trap does not fire - but the next change to the effort tier
    # would red it with nothing in the test to say why. The shape is
    # the trap, not the string.
    script = {"front": [{"content": "Your flight is at 6pm tomorrow."},
                        {"content": "Six pm."}]}
    app, srv = make_app(tmp_path, script)

    async def go():
        graph = await FakeGraph().start()
        ch, tg = wire(app, monkeypatch, graph)
        await ch.start()
        try:
            await app.handle({"text": "my flight is at 6pm tomorrow",
                              "message_id": 401})
            body = body_for("what time is my flight?", mid="wamid.9")
            status, _ = await http(ch.port, "POST", "/webhook", body,
                                   {"X-Hub-Signature-256": sign(body)})
            assert status == 200
            for _ in range(200):
                if wa_texts(graph):
                    break
                await asyncio.sleep(0.02)
        finally:
            await ch.close()
            await graph.stop()
        return tg

    run(go())
    assert "my flight is at 6pm tomorrow" in front_prompts(srv)[-1]
    srv.stop()
