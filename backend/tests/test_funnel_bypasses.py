"""Every door into his chat, one at a time.

tests/test_outgoing.py keeps the ledger: it scans every module for a send
that goes round the funnel and fails when the set changes. This file holds
the behaviour behind each entry as it is closed - a site that skipped the
funnel was not caught by a symbol going missing, it was caught by a message
that arrived with no record of it.

One site per section, added as it is fixed, and its line comes out of the
ledger in the same commit.
"""

import asyncio

from solus import tools
from test_core import make_app


def run(c):
    return asyncio.run(c)


def _ctx(store):
    ctx = tools.ToolContext(None, store)
    ctx.is_worker = False
    return ctx


def _said(app):
    return [text for kind, text in app.tg.sent if kind == "text"]


def _rows(app):
    return [r[0] for r in app.store.db.execute(
        "SELECT content FROM messages WHERE session='chat'"
        " AND role='assistant' ORDER BY id").fetchall()]


# ---- tools.py::_set_reminder, the reminder ack ----

def test_the_reminder_ack_is_recorded_like_every_other_send(tmp_path):
    """A reminder ack that skips the funnel leaves no row, so nothing can
    later answer "was he told?" about a reminder he is waiting for."""
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        app._current_msg_id = 7
        app._reminder_acked = False
        run(tools._set_reminder({"minutes": 2, "text": "drink water"},
                                _ctx(app.store), app))
        sent = _said(app)
        assert len(sent) == 1, sent
        assert "drink water" in sent[0], sent[0]
        assert _rows(app) == sent, (_rows(app), sent)
        assert app._reminder_acked is True
    finally:
        srv.stop()


# ---- goals.py, a goal speaking ----

def test_a_goal_speaking_is_recorded_like_every_other_send(tmp_path):
    """The goals module builds its own send closure, which called the
    transport directly: a goal wrapping up reached him with no row, so
    "did he hear about this goal?" had no answer."""
    from solus import goals as _goals
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        _goals.register(app)
        run(app.goals._finish({"status": "done", "id": 1,
                               "text": "ship the thing",
                               "note": "halfway"}))
        sent = _said(app)
        assert len(sent) == 1, sent
        assert "ship the thing" in sent[0], sent[0]
        assert _rows(app) == sent, (_rows(app), sent)
    finally:
        srv.stop()


# ---- watch.py, a watch firing ----

def test_a_watch_firing_is_recorded_like_every_other_send(tmp_path):
    """The watcher builds the same kind of closure, with the same hole: a
    watch that fired reached him with no row behind it."""
    from solus import watch as _watch
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        _watch.register(app)
        run(app.watch._say(["solus: the page changed - look at it."]))
        sent = _said(app)
        assert len(sent) == 1, sent
        assert "the page changed" in sent[0], sent[0]
        assert _rows(app) == sent, (_rows(app), sent)
    finally:
        srv.stop()
