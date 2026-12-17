"""The funnel does not say the same line twice for the same ask.

Every other guard against a duplicate is a mark written after the line went
out, so the one place a line leaves had none of its own: a sweep that ran
twice, or a retry ladder whose first attempt landed, put the same sentence in
front of him twice.

THE ASK IS PART OF THE KEY. On channel and text alone the backstop goes quiet
on a new question - two different asks that both answer "Done." inside ten
seconds, or the same question asked twice - and handing the caller the first id
makes the retry ladder believe a line went that never did. One line delivered
twice for ONE request is what this is for, so the request is in the key, and
both directions are pinned here.
"""
from solus import agent as A
from test_core import make_app, run


def _app(tmp_path):
    app, srv = make_app(tmp_path, [])
    seen = []
    app.trace = lambda ev, **kw: seen.append((ev, kw))
    return app, srv, seen


def test_the_same_line_for_the_same_ask_is_dropped_and_recorded(tmp_path):
    app, srv, seen = _app(tmp_path)
    try:
        run(app._say("the same line", reply_to=7))
        run(app._say("the same line", reply_to=7))
    finally:
        srv.stop()
    assert len(app.tg.sent) == 1, app.tg.sent
    dropped = [kw for ev, kw in seen if ev == "duplicate_suppressed"]
    assert len(dropped) == 1, seen
    assert dropped[0]["chars"] == len("the same line"), dropped
    assert dropped[0]["ask"] == "7", dropped


def test_the_same_line_for_two_different_asks_is_delivered_twice(tmp_path):
    """He asks two different things; both answers happen to be "Done.".

    The second is a new answer to a new question and must reach him, however
    close behind the first it is.
    """
    app, srv, seen = _app(tmp_path)
    try:
        run(app._say("Done.", reply_to=7))
        run(app._say("Done.", reply_to=8))
    finally:
        srv.stop()
    assert len(app.tg.sent) == 2, app.tg.sent
    assert not [kw for ev, kw in seen if ev == "duplicate_suppressed"], seen


def test_the_same_sentence_a_minute_later_is_not_a_duplicate(tmp_path):
    """The window is short: two identical sentences later are a person
    talking, and a backstop that never sends twice is not a backstop."""
    app, srv, seen = _app(tmp_path)
    try:
        run(app._say("the same line", reply_to=7))
        # half a minute later: older than the window, and the case a widened
        # window would wrongly swallow
        for key in list(app.__dict__.get("_said_recently", {})):
            ts, mid = app._said_recently[key]
            app._said_recently[key] = (ts - 30, mid)
        run(app._say("the same line", reply_to=7))
    finally:
        srv.stop()
    assert len(app.tg.sent) == 2, app.tg.sent
    assert not [kw for ev, kw in seen if ev == "duplicate_suppressed"]


def test_a_different_line_is_never_dropped(tmp_path):
    app, srv, seen = _app(tmp_path)
    try:
        run(app._say("one line", reply_to=7))
        run(app._say("another line", reply_to=7))
    finally:
        srv.stop()
    assert len(app.tg.sent) == 2, app.tg.sent
    assert not [kw for ev, kw in seen if ev == "duplicate_suppressed"]


def test_the_window_is_the_configured_one(tmp_path, monkeypatch):
    """Pinned to the constant, so the window cannot grow by accident: with it
    set to zero the same line goes twice."""
    app, srv, seen = _app(tmp_path)
    monkeypatch.setattr(A, "DUPLICATE_WINDOW_S", 0.0)
    try:
        run(app._say("the same line", reply_to=7))
        run(app._say("the same line", reply_to=7))
    finally:
        srv.stop()
    assert len(app.tg.sent) == 2, app.tg.sent
