"""Lifting a global stop is announced everywhere he can see it (12-16).

/pause is the one command that stops everything. Until now, lifting it said
nothing outside the chat that asked: a resume from the app answers nothing at
all, and a resume typed by someone holding his chat was invisible everywhere
else. He would find out by noticing work happening again.

A second factor would not help here - a code delivered to the same phone is
the same factor twice. Being told is what helps, so the notice goes to every
chat the channel knows, with when the stop began and the reason he gave.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def _lines(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_lifting_a_stop_is_announced_on_every_chat(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.tg.chat_id = 11
        app.tg.known_chats = lambda: [11, 22]
        app.pause("testing the box")

        async def go():
            app.resume()
            await asyncio.sleep(0.05)
        run(go())

        said = [l for l in _lines(app) if "back on" in l.lower()]
        assert len(said) == 2, _lines(app)
        assert set(app.tg.chat_targets[-2:]) == {11, 22}
        assert all("testing the box" in l for l in said), said
        assert not app.paused
    finally:
        srv.stop()


def test_the_notice_says_when_the_stop_began(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.pause("a reason")
        note = app.pause_note()
        line = app.resume_line(note)
        assert "back on" in line.lower()
        assert "stopped since" in line and "a reason" in line, line
    finally:
        srv.stop()


def test_a_resume_when_nothing_was_stopped_says_nothing(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.tg.known_chats = lambda: [11]

        async def go():
            app.resume()
            await asyncio.sleep(0.05)
        run(go())
        assert not [l for l in _lines(app) if "back on" in l.lower()]
    finally:
        srv.stop()


def test_a_chat_that_could_not_be_told_is_in_the_trace(tmp_path):
    """A notice that reached one chat of two is a fact about the box, not
    something to infer from a message that did not arrive."""
    app, srv = _app(tmp_path)
    try:
        app.tg.chat_id = 11
        app.tg.known_chats = lambda: [11, 22]
        real_send = app.tg.send

        async def send(text, reply_to=None, buttons=None, chat_id=None):
            if chat_id == 22:
                raise RuntimeError("no route")
            return await real_send(text, reply_to=reply_to,
                                   buttons=buttons, chat_id=chat_id)
        app.tg.send = send
        app.pause("a reason")

        async def go():
            app.resume()
            await asyncio.sleep(0.05)
        run(go())
        with open(app._log_path, encoding="utf-8") as f:
            log = f.read()
        # the fan-out moved into the transport with the funnel (main 12-16),
        # so the event moved with it: the rule is that a chat which could not
        # be told is in the trace, not the name of the event that says so
        assert "proactive_send_failed" in log, log[-500:]
        assert "RuntimeError" in log, log[-500:]
    finally:
        srv.stop()
