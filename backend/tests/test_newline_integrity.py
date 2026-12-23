"""The answer arrives with the shape it was written in.

A model answer with single newlines - a list, a code fence, a paragraph with
one break - used to reach storage as one paragraph: the false-secret-refusal
guard tidied the gap its own edit left with a global whitespace collapse, and
"\\n\\n" is two whitespace characters too. 26 newlines in, 4 stored, on every
channel. The guard still does its job; the answer keeps its shape.
"""

import asyncio

from test_core import make_app, run
from test_whatsapp import FakeGraph, creds, OWNER
from stick import whatsapp as wa
from stick import mirror
import test_message_shape as shape

ANSWER = (
    "Here is the plan for the move.\n"
    "- book the van on Monday\n"
    "- cancel the broadband on Tuesday\n"
    "- hand the keys back on the 30th\n"
    "\n"
    "The command that lists what is left:\n"
    "```python\n"
    "for box in boxes:\n"
    "    if box.sealed:\n"
    "        print(box.label)\n"
    "```\n"
    "\n"
    "One last thing: the deposit comes back after the inspection.\n"
)


class FakeAppAPI:
    def __init__(self):
        self.events = []

    def emit(self, type_, **fields):
        self.events.append((type_, fields))
        return len(self.events)

    def history_id_of(self, message_id):
        return None

    def record_user(self, text, attachments=None):
        return 1


def wire(app, monkeypatch, graph):
    tg = shape.RecordingTelegram()
    ch = wa.WhatsApp(creds(), app.store, on_message=app.handle, port=0)
    api = FakeAppAPI()
    monkeypatch.setattr(wa, "GRAPH", f"http://127.0.0.1:{graph.port}")
    app.tg = mirror.MirrorTG(wa.ChannelTG(tg, ch, default_of=app._channel_now),
                             api)
    return tg, ch, api


def stored(app):
    rows = app.store.history("chat", 10)
    return [str(r["content"]) for r in rows if r["role"] == "assistant"]


def test_the_answer_is_stored_with_the_shape_the_model_wrote(tmp_path,
                                                            monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": ANSWER}] * 2})
    graph = None

    async def go():
        nonlocal graph
        graph = await FakeGraph().start()
        tg, ch, api = wire(app, monkeypatch, graph)
        try:
            await app.handle({"text": "what is left for the move?", "message_id": 1})
            # the same answer taken on WhatsApp: one conversation, two doors
            await ch._dispatch(ch.item_for(
                {"id": "wamid.shape", "type": "text",
                 "text": {"body": "and again for the move?"}}, OWNER))
            for _ in range(100):
                if tg.payloads and api.events:
                    break
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.1)
        finally:
            await ch.close()
            await graph.stop()
        return tg, api

    tg, api = run(go())
    got = stored(app)[0]
    # character for character, apart from trailing whitespace
    assert got.rstrip() == ANSWER.rstrip(), (got.count("\n"),
                                             ANSWER.count("\n"))
    assert got.rstrip().count("\n") == ANSWER.rstrip().count("\n")
    # the list is a list, and the fence keeps its indentation
    assert "- book the van on Monday\n- cancel the broadband on Tuesday" in got
    assert "    if box.sealed:\n        print(box.label)" in got
    # and the same text is what went out: Telegram, WhatsApp, the app
    sent = " ".join(shape.strip_html(p) for p in tg.texts())
    assert tg.payloads, ("no telegram payloads", len(api.events))
    assert sent, ("empty sent", [p.get("text") for p in tg.payloads][:3])
    for line in ("- hand the keys back on the 30th",
                 "    if box.sealed:", "        print(box.label)"):
        assert line in sent, (line, [str(p.get("text"))[:80]
                                    for p in tg.payloads][:3], sent[:200])
    wsent = " ".join(shape.wa_bodies(graph))
    for line in ("- hand the keys back on the 30th",
                 "    if box.sealed:", "        print(box.label)"):
        assert line in wsent, (line, wsent[:200])
    assert api.events and api.events[0][1]["text"].rstrip() == ANSWER.rstrip()
    assert len([1 for t, _ in api.events if t == "reply"]) == 2
    srv.stop()


def test_a_worker_result_keeps_its_shape_too(tmp_path):
    """The result a worker returns goes through the same storage and the
    same delivery: a list and a fence survive there as well."""
    app, srv = make_app(tmp_path, {})
    # quiet hours hold a task result between 23:00 and 07:00, so this was red
    # at night and green by day with the body empty. Pinned off through the
    # config the product reads; the test is about the shape of the delivered
    # text, not the hour it is delivered.
    app.cfg.quiet_start = app.cfg.quiet_end = 0
    try:
        tid = app.store.task_create("move", "plan the move")
        app.store.task_finish(tid, "done", ANSWER, [])
        run(app._deliver({"task_id": tid, "ok": True, "text": ANSWER,
                          "files": []}))
        sent = [t for k, t in app.tg.sent if k == "text"]
        body = " ".join(sent)
        assert "- hand the keys back on the 30th" in body
        assert "    if box.sealed:" in body
        assert "        print(box.label)" in body
    finally:
        srv.stop()


def test_the_guard_it_was_covering_for_still_works():
    """The collapse was tidying the gap left by dropping a false secret
    refusal. That sentence is still dropped, and the answer keeps its
    shape while it happens."""
    from stick.agent import _drop_false_secret_refusal
    reply = ("Keep PINs and codes out of chat. I won't save that. Got it.\n"
             "- teal\n- Meera")
    out = _drop_false_secret_refusal(reply, "my favourite colour is teal "
                                            "and my sister is Meera")
    assert "PINs" not in out and "won't save" not in out
    assert out.count("\n") == reply.count("\n")
    assert out.startswith("Got it.")
    assert "- teal\n- Meera" in out
    # a real secret keeps the refusal whole, shape included
    keep = "Keep PINs and codes out of chat.\n- nothing else"
    assert _drop_false_secret_refusal(
        keep, "my pin is 4821") == keep
