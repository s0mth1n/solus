"""One restart notice per message, and it says what actually happened (#275).

Live at e34f973f: a message was waiting when the app stopped (providers were
rate-limited, so the turn parked). On boot the app queue gained two lines
about that one message - "I restarted while I was working on ... It did not
finish" and "I restarted before I started: ..." - which contradict each other
and give two different next steps. Neither reached his chat.

Two writers decided a line for the same message: the turn-cut writer (a turn
row was open) and the dropped-message writer (the app's pending queue still
held it). One message, one line: a message with a cut turn row is the
started-and-cut case, and it comes out of the pending queue before anything
reads it.
"""
import asyncio
import json
import time

from test_core import make_app, run

ASK = "what is the capital of France?"


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    return app, srv


def _seed_turn(app, text, chat="chat"):
    app.store.db.execute(
        "INSERT INTO turns(msg_id, chat, text, ts, stage) VALUES (?,?,?,?,?)",
        (1, chat, text, time.time(), "running"))
    app.store.db.commit()


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_a_cut_message_still_in_the_pending_queue_gets_one_line(tmp_path):
    """Both sources name the same message: one line, and it is the one that
    says it was started and did not finish."""
    app, srv = _app(tmp_path)
    try:
        _seed_turn(app, ASK)
        app.store.kv_set("pending_msgs", json.dumps({"5": ASK}))
        run(asyncio.wait_for(app._boot_recovery(), 30))
        lines = [t for t in _texts(app) if "capital of France" in t]
        assert len(lines) == 1, _texts(app)
        assert "while I was working on" in lines[0], lines
        assert "before I started" not in lines[0], lines
    finally:
        srv.stop()


def test_a_message_that_never_started_gets_the_never_started_line(tmp_path):
    """No turn row, only the pending queue: the honest line is that it had not
    started, and it is one line."""
    app, srv = _app(tmp_path)
    try:
        app.store.kv_set("pending_msgs", json.dumps({"5": ASK}))
        run(asyncio.wait_for(app._boot_recovery(), 30))
        lines = [t for t in _texts(app) if "capital of France" in t]
        assert len(lines) == 1, _texts(app)
        assert "before I started" in lines[0], lines
        assert "while I was working on" not in lines[0], lines
    finally:
        srv.stop()


def test_the_cut_line_is_said_proactively_so_it_reaches_his_chat(tmp_path):
    """A boot line with no reply target went to whichever chat was last, and on
    a box where that is unknown it reached the app queue only - the live run
    had an empty chat for 25 seconds after the restart."""
    app, srv = _app(tmp_path)
    said = []
    orig = app._say

    async def spy(text, **kw):
        said.append((str(text), dict(kw)))
        return await orig(text, **kw)
    app._say = spy
    try:
        _seed_turn(app, ASK)
        run(asyncio.wait_for(app._boot_recovery(), 30))
        cut = [(t, kw) for t, kw in said if "capital of France" in t
               and "while I was working on" in t]
        assert cut, said
        assert cut[0][1].get("proactive") is True, cut[0][1]
    finally:
        srv.stop()
