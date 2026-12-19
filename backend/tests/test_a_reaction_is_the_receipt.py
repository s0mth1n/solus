"""A reaction is the receipt for work taken on (issue #308).

VISION.md: a message gets "an answer, a short line, or a visible sign that it
landed". Taking work on already leaves a reaction on the message it came from,
so a bare start line on top of it is the same news twice. A line that carries
something he needs - a figure, a link, a question - still goes.
"""
from solus import reacts
from test_core import make_app, run


def _texts(app):
    return [t for k, t in app.tg.sent if k == "text"]


def _task(app, title="check the fare"):
    return app.store.task_create(title, title, origin_msg=41)


def test_a_reaction_on_the_ask_is_the_receipt(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = _task(app)

        async def go():
            app._react_pick(41, reacts.QUEUED)  # taking the work on
            return await app._ack_task(tid, 41, "check the fare")
        assert run(go()) is False
        assert _texts(app) == [], _texts(app)
        assert app.store.task_acked(tid), "the row is still owed its ack"
    finally:
        srv.stop()


def test_without_a_reaction_the_start_line_still_goes(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        tid = _task(app)
        run(app._ack_task(tid, 41, "check the fare"))
        assert _texts(app), "no receipt at all"
    finally:
        srv.stop()


def test_a_line_that_carries_something_is_never_swallowed(tmp_path):
    """The receipt may swallow a bare line, never information."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        async def go():
            app._react_pick(41, reacts.QUEUED)
            return (app._ack_reaction_is_the_receipt(
                        41, "Working on the 1299 fare now."),
                    app._ack_reaction_is_the_receipt(
                        41, "See https://example.com/fares now."),
                    app._ack_reaction_is_the_receipt(41, "Looking at that now."))
        carried, linked, bare = run(go())
        assert carried is False, "a figure in the line was swallowed"
        assert linked is False, "a link in the line was swallowed"
        assert bare is True, "a bare line is the reaction's job"
    finally:
        srv.stop()
