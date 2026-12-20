"""A turn that armed a start line and said nothing else sends that line.

The start line is held for a moment so a task that answers in milliseconds
costs one message instead of two (34ddcd7c). The cost of holding it is a window
the design did not name: the turn is over, he has been told nothing, and the
only thing that will speak for it is a timer. If the process goes away in that
window he never hears anything, and if the timer is long he waits on something
he cannot see.

So the turn end is where the line is accounted for: either the answer is in hand
and the line is dropped, or the line goes out now.
"""
import asyncio
import json

from test_core import make_app, run


def _capture(app):
    sent = []

    async def send(t, reply_to=None, buttons=None):
        sent.append((t, reply_to))
        return len(sent)

    app.tg.send = send
    return sent


def _parked(app):
    app.store.kv_set("parked_tasks", json.dumps(
        [{"title": "Deserts table", "brief": "make a deserts table",
          "origin": 1, "ts": 1.0}]))


def test_a_turn_that_ends_with_an_armed_line_sends_it(tmp_path):
    """The armed delay is an hour: nothing but the turn-end flush can speak."""
    app, srv = make_app(tmp_path, [])
    app.cfg.ack_delay_s = 3600.0
    app._start_worker = lambda *a, **k: None      # the work keeps running
    sent = _capture(app)
    seen = []
    orig = app.trace
    app.trace = lambda e, **f: (seen.append(e), orig(e, **f))

    async def go():
        await app.handle({"text": "make a deserts table", "message_id": 5})
        # the flush is armed on a short grace, not sent inside the turn, so the
        # wait belongs inside the loop (asyncio.run closes it when handle
        # returns)
        for _ in range(100):
            if sent:
                break
            await asyncio.sleep(0.05)

    try:
        run(asyncio.wait_for(go(), 30))
        assert sent, "the turn ended with a line armed and nothing said"
        # the flush is the speaker, which is this test's subject: the ack's
        # wording belongs to whichever delegate path ran, and a fast-delegated
        # ask says "Building that now." rather than naming the job
        assert "ack_flushed_at_turn_end" in seen, seen[-5:]
    finally:
        srv.stop()


def test_a_turn_that_ends_with_the_answer_sends_only_the_answer(tmp_path):
    """The other half: when the answer is in hand the armed line is dropped, so
    the turn still costs one message."""
    app, srv = make_app(tmp_path, [])
    app.cfg.ack_delay_s = 3600.0
    sent = _capture(app)

    async def go():
        await app.handle({"text": "make a deserts table", "message_id": 6})
        for _ in range(200):
            if sent:
                break
            await asyncio.sleep(0.05)

    try:
        run(asyncio.wait_for(go(), 30))
        assert len(sent) == 1, sent
        _tid = app.store.tasks()[0]["id"]
        assert _tid in (app.__dict__.get("_ack_skip") or set()), (
            "the answer came first and the start line was not dropped", _tid)
    finally:
        srv.stop()


def test_a_turn_that_spoke_does_not_add_the_armed_line(tmp_path):
    """The flush is for a turn that said nothing. A turn that answered with its
    own words has already spoken, and an extra line would be the second message
    this mechanism exists to avoid."""
    app, srv = make_app(tmp_path, [])
    sent = _capture(app)
    seen = []
    orig = app.trace
    app.trace = lambda e, **f: (seen.append(e), orig(e, **f))
    try:
        async def go():
            app.__dict__["_turn_acks"] = [(1, 5, "make a deserts table")]
            app.__dict__["_turn_said"] = 1
            app._flush_armed_acks()
            await asyncio.sleep(0.1)

        run(asyncio.wait_for(go(), 30))
        assert not sent, sent
        assert "ack_flush_not_needed" in seen, seen[-5:]
    finally:
        srv.stop()
