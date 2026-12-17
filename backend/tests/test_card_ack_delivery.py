"""An answer to a card that could not be sent is not an answer he got.

_resolve_card recorded the answer and set the card's event either way - the
tap IS the approval, and that part is right - but the line that tells him so
was sent with its id thrown away. A refused confirmation therefore left a card
marked answered, nothing on the wire, and a trace that read "approval_answered"
as if he had been told.

_say_photo_doc had the same shape one lane over: it wrote the assistant row
BEFORE the send, so the next turn read a line as delivered that never went out.

Both keep the id now, and a refusal is traced as a refusal.
"""

import asyncio

from test_core import make_app


def _turn(tmp_path, answer="ok"):
    app, srv = make_app(tmp_path, {"front": [{"content": answer}] * 4,
                                   "worker": [{"content": "done"}] * 2})
    events = []
    app.trace = lambda name, **kw: events.append(name)
    return app, srv, events


def _card(app, tid=7):
    app._may_grant = lambda *a, **k: ""
    app._card_name = lambda pend: "the water filter"
    pend = {"task": 1, "answered": False, "granted": None,
            "event": asyncio.Event(), "card": {"id": "c1"},
            "action_key": "", "choice": "", "mid": None}
    app.pending_approvals[tid] = pend
    return pend


def _refusing(app, prefix=""):
    orig = app._say

    async def maybe_refusing(text, *a, **k):
        if str(text).startswith(prefix):
            return 0                      # the transport refused it
        return await orig(text, *a, **k)

    app._say = maybe_refusing


def test_a_refused_card_ack_is_not_traced_as_an_answer_he_got(tmp_path):
    app, srv, events = _turn(tmp_path)
    try:
        pend = _card(app)
        _refusing(app, "Approved by your reply")
        ok = asyncio.run(app._resolve_card(7, True, 55, via="tap"))
    finally:
        srv.stop()
    assert ok is True, "the tap is still the approval"
    assert pend["answered"] is True, "the answer must still be recorded"
    assert "approval_answered" not in events, (
        "a refused confirmation was traced as an answer he got: %r" % (events,))
    assert "approval_answered_unsaid" in events, events


def test_a_card_ack_that_lands_keeps_the_message_id(tmp_path):
    app, srv, events = _turn(tmp_path)
    try:
        pend = _card(app)
        ok = asyncio.run(app._resolve_card(7, True, 55, via="tap"))
    finally:
        srv.stop()
    assert ok is True
    assert "approval_answered" in events and \
        "approval_answered_unsaid" not in events, events
    assert pend.get("ack_mid"), (
        "the id of the line that told him is not kept: %r" % (pend,))


def _assistant_rows(app):
    return [r["content"] for r in app.store.db.execute(
        "SELECT content FROM messages WHERE session='chat' "
        "AND role='assistant'").fetchall()]


def test_a_refused_photo_line_writes_no_assistant_row(tmp_path):
    app, srv, events = _turn(tmp_path)
    try:
        _refusing(app, "Sunny")
        asyncio.run(app._say_photo_doc("Sunny in Pune.", "what's the weather",
                                      12))
        rows = _assistant_rows(app)
    finally:
        srv.stop()
    assert not any("Sunny in Pune." in r for r in rows), (
        "a refused line was written as a row he was told: %r" % (rows,))
    assert "photo_doc_unsaid" in events, events


def test_a_photo_line_that_lands_writes_the_row(tmp_path):
    app, srv, events = _turn(tmp_path)
    try:
        asyncio.run(app._say_photo_doc("Sunny in Pune.", "what's the weather",
                                      12))
        rows = _assistant_rows(app)
    finally:
        srv.stop()
    assert any("Sunny in Pune." in r for r in rows), rows
    assert "photo_doc_unsaid" not in events, events
