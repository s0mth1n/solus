"""A watch row names what it is watching (12-16).

A topic watch searches for its words and is stored with no url, so the
listing's "every 1h: <url>" tail printed a colon and nothing after it: a row
he could not name. The id in front of it was eaten by the outgoing id
scrubber, so the row had neither a name nor a handle.

Worse than a watch that is not listed: this looks like something is running
that he cannot identify or stop. A row with no words and no url says so
rather than inventing a label.
"""
import os

import pytest
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_core import make_app, run


pytestmark = pytest.mark.greencheck_targets('stick/agent.py')

def _app(tmp_path):
    return make_app(tmp_path, {"front": [], "worker": []})


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"][-1]


def test_a_topic_watch_is_listed_by_its_words(tmp_path):
    app, srv = _app(tmp_path)
    try:
        wid = app.store.watch_add("", "topic", None, 3600,
                                  time.time() + 60, kind="topic",
                                  topic="stick agent release")
        run(app._command("/watches", {"message_id": 1}))
        said = _said(app)
        assert f"#{wid}" in said, said
        assert "topic 'stick agent release'" in said, said
        assert not said.rstrip().endswith(":"), said
    finally:
        srv.stop()


def test_a_topic_watch_with_no_words_says_so_and_keeps_its_id(tmp_path):
    app, srv = _app(tmp_path)
    try:
        wid = app.store.watch_add("", "topic", None, 3600,
                                  time.time() + 60, kind="topic", topic=None)
        run(app._command("/watches", {"message_id": 1}))
        said = _said(app)
        assert f"#{wid}" in said, said
        assert "no search words recorded" in said, said
    finally:
        srv.stop()


def test_a_page_watch_still_shows_its_pattern_and_url(tmp_path):
    app, srv = _app(tmp_path)
    try:
        wid = app.store.watch_add("https://example.com/prices", "contains",
                                  "in stock", 3600, time.time() + 60)
        run(app._command("/watches", {"message_id": 1}))
        said = _said(app)
        assert f"#{wid}" in said, said
        assert "contains 'in stock'" in said, said
        assert "https://example.com/prices" in said, said
    finally:
        srv.stop()
