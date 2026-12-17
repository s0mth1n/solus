"""A fast ask whose answer fails to send still says something, once.

5cb4a761 defers the start line so a task that answers in milliseconds costs one
message instead of two, and _drop_ack cancels that line the moment a result is
in hand - before the send. A send that then raises took both: the answer never
arrived, and the line that would have stood for it was already cancelled. He
was told nothing at all, which for a fast ask looks exactly like a message he
never sent.

The rule this pins: a dropped start line goes back when the answer did not
land, in the same words a slow task gets, and only once.
"""
import asyncio

from test_core import make_app


def _said(app):
    return [t for k, t in app.tg.sent if k == "text"]


def _drive(tmp_path, fail_delivery=True):
    app, srv = make_app(tmp_path, {"front": [{"content": "on it"}] * 2,
                                  "worker": [{"content": "the answer"}] * 2})
    calls = []
    if fail_delivery:
        async def failing(res):
            calls.append(res)
            raise RuntimeError("send failed")
        app._deliver = failing

    async def go():
        await app.handle({"text": "write me a poem about rain",
                          "message_id": 900})
        for _ in range(200):
            r = app.store.task_get(1)
            if r is not None and r["status"] in ("done", "failed"):
                break
            await asyncio.sleep(0.05)
        # the armed line, if it is going to fire, fires on its own timer
        await asyncio.sleep(0.2)
    asyncio.run(asyncio.wait_for(go(), 60))
    srv.stop()
    return app, calls


def test_a_fast_ask_whose_answer_fails_still_says_something(tmp_path):
    app, calls = _drive(tmp_path)
    said = _said(app)
    assert calls, "the delivery was never attempted, so this proves nothing"
    assert said, ("the answer failed to send and nothing else was said: he is "
                  "left with no sign the ask was ever picked up")
    assert len(said) == 1, f"one ask, one line: {said}"
    assert "now" in said[0].lower(), said


def test_a_landed_answer_is_not_followed_by_the_line_it_replaced(tmp_path):
    """The other direction, so the fix cannot be "always send both": when the
    answer lands, the start line stays dropped."""
    app, calls = _drive(tmp_path, fail_delivery=False)
    said = _said(app)
    assert any("answer" in t.lower() for t in said), said
    assert len(said) == 1, f"one ask, one message: {said}"
