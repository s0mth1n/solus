"""The /watches entry covers the watches the command lists (12-16).

A watch row is a page (kind=url) or a search topic (kind=topic, stored with no
url); tools._watch_add writes both, and /watches lists both. The catalog said
only "URL watches", which was true when the entry was written and stopped
being true when topic watches arrived.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tests.test_core import make_app, run


def _app(tmp_path):
    app, srv = make_app(tmp_path, [])
    said = []

    async def _say(text, *a, **k):
        said.append(text)

    app._say = _say
    return app, said, srv


def _entry(app, name):
    return next(c for c in app._commands()["commands"] if c["name"] == name)


def test_a_topic_watch_is_listed_and_the_entry_names_both_kinds(tmp_path):
    app, said, srv = _app(tmp_path)
    try:
        due = time.time() + 60
        app.store.watch_add("https://example.com/prices", "changed", None,
                            3600, due)
        app.store.watch_add("", "topic", None, 3600, due, kind="topic",
                            topic="solus agent release")
        assert run(app._command("/watches", {"message_id": 1})) is True
        text = said[-1]
        assert "#1 changed" in text and "#2 topic" in text, text
        summary = _entry(app, "/watches")["summary"]
        assert "topic" in summary.lower(), summary
    finally:
        srv.stop()
