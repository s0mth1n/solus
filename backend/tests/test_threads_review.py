"""The weekly stale-thread review (row 45).

Silence is the default and one line is the whole output: a review that says
"all clear" is a message he has to read for nothing, and a list dump is a
message he will not read at all.
"""
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from stick import people, threads  # noqa: E402
from test_core import make_app  # noqa: E402

DAY = 86400
NOW = time.time()


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.said = []

    async def say(text, **kw):
        app.said.append(text)
        return True
    app._say = say
    app.trace = lambda *a, **k: None
    return app, srv


def _owe(app, who, what, days_ago):
    people.record_promise(app.store, what, who, said_at=NOW - days_ago * DAY)


def test_a_promise_older_than_a_week_is_named_with_its_age(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _owe(app, "Rahul", "send the deck", 9)
        rows = threads.stale(app.store, now=NOW)
        assert len(rows) == 1 and rows[0]["person"] == "Rahul", rows
        text = threads.line(rows, now=NOW)
        assert "Rahul" in text and "send the deck" in text, text
        assert "9 days" in text, text
        assert text.startswith("One thing I owe"), text
    finally:
        srv.stop()


def test_a_fresh_promise_is_not_stale(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _owe(app, "Priya", "send the invoice", 2)
        assert threads.stale(app.store, now=NOW) == []
        assert threads.line([], now=NOW) == ""
    finally:
        srv.stop()


def test_three_are_named_and_the_rest_counted(tmp_path):
    app, srv = _app(tmp_path)
    try:
        for who, days in (("Rahul", 30), ("Priya", 20), ("Suresh", 15),
                          ("Anita", 12), ("Vikram", 10)):
            _owe(app, who, f"thing for {who}", days)
        text = threads.line(threads.stale(app.store, now=NOW), now=NOW)
        assert text.count(" - ") == 3, text
        assert "and 2 more" in text, text
        assert "5 things I owe people" in text, text
    finally:
        srv.stop()


def test_the_review_says_nothing_when_nothing_is_stale(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _owe(app, "Priya", "send the invoice", 1)
        assert asyncio.run(threads.weekly_review(app, now=NOW)) == ""
        assert app.said == [], "a review with nothing to say spoke anyway"
    finally:
        srv.stop()


def test_the_review_says_one_line_and_only_once_a_day(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _owe(app, "Rahul", "send the deck", 9)
        first = asyncio.run(threads.weekly_review(app, now=NOW))
        assert first and len(app.said) == 1, app.said
        again = asyncio.run(threads.weekly_review(app, now=NOW + 60))
        assert again == "" and len(app.said) == 1, "the review repeated itself"
        # and the next day it is a review again
        assert asyncio.run(threads.weekly_review(app, now=NOW + 2 * DAY))
        assert len(app.said) == 2
    finally:
        srv.stop()
