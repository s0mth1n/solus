"""/new marks a topic in the same chat, and the catalog says topic (12-16).

The handler writes a boundary marker and clears nothing: the thread, its
summary and every memory stay, which is what its own reply says ("It is the
same chat"). The catalog line promised "Start a fresh conversation", which
reads as a reset - that is the app's chat/clear path, not this command.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from solus.agent import CHAT_SESSION
from tests.test_core import make_app, run


def _app(tmp_path):
    app, _srv = make_app(tmp_path, [])
    said = []

    async def _say(text, *a, **k):
        said.append(text)

    app._say = _say
    return app, said


def _summary(app, name):
    return {c["name"]: c["summary"]
            for c in app._commands()["commands"]}[name]


def test_new_marks_a_topic_and_keeps_the_thread(tmp_path):
    app, said = _app(tmp_path)
    app.store.add_message(CHAT_SESSION, "user", "the earlier question")
    app.store.add_message(CHAT_SESSION, "assistant", "the earlier answer")
    assert run(app._command("/new", {"message_id": 1})) is True
    kept = [r["content"] for r in app.store.history(CHAT_SESSION, 10)]
    assert "the earlier question" in kept, kept
    assert "the earlier answer" in kept, kept
    assert "same chat" in said[-1], said[-1]


def test_the_catalog_line_names_what_the_handler_does(tmp_path):
    app, _said = _app(tmp_path)
    summary = _summary(app, "/new")
    assert "topic" in summary.lower(), summary
    assert "conversation" not in summary.lower(), summary
