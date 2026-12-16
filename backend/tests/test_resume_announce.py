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
