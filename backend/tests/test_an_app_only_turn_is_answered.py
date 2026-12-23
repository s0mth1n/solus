"""An app-only turn answered him, and the record says so without inventing an id.

NullTG is app-only mode: no chat, the app mirror is the front door. Its send
answers 0 because there is no message id to give, and the funnel read that as
"nothing went": no assistant row, no said row, and the turn left at
stage='running' for the boot sweep to read as abandoned. "Why did you say that"
had nothing to answer from, on every single app-only turn.

So the funnel keeps two facts apart. `_went` stays the transport's own answer -
the message id where there is one, and the only thing a mid is ever read from.
`_ok` says the turn answered, and it is true when the transport reports it has
no ids at all. Nothing carries an id the transport did not give.
"""
import asyncio

from test_core import make_app
from stick.telegram import NullTG


def _app(tmp_path, answer="hello there, all done"):
    app, srv = make_app(tmp_path, {"front": [{"content": answer}]})
    return app, srv


def _said(app):
    return [dict(r) for r in app.store.db.execute(
        "SELECT mid, row_id, text FROM said ORDER BY id").fetchall()]


def _turns(app):
    return [dict(r) for r in app.store.db.execute(
        "SELECT stage FROM turns ORDER BY id").fetchall()]


def _assistant_rows(app):
    return [r["content"] for r in app.store.db.execute(
        "SELECT content FROM messages WHERE role='assistant'").fetchall()]


def test_an_app_only_turn_ends_answered_with_a_row(tmp_path):
    app, srv = _app(tmp_path)
    app.tg = NullTG()
    try:
        asyncio.run(asyncio.wait_for(
            app.handle({"text": "hi", "message_id": 7}), 30))
        assert _assistant_rows(app), "the reply left no row at all"
        assert len(_said(app)) == 1, _said(app)
        assert [t["stage"] for t in _turns(app)] == ["answered"], _turns(app)
    finally:
        srv.stop()


def test_an_app_only_said_row_carries_no_invented_id(tmp_path):
    app, srv = _app(tmp_path)
    app.tg = NullTG()
    try:
        asyncio.run(asyncio.wait_for(
            app.handle({"text": "hi", "message_id": 7}), 30))
        rows = _said(app)
        assert rows, "no said row to check"
        assert rows[0]["mid"] is None, (
            "the record carries an id this transport never gave: %r"
            % (rows[0]["mid"],))
    finally:
        srv.stop()


def test_the_telegram_path_still_stores_the_real_id(tmp_path):
    """The guard on the funnel change: where there is an id, it is still the
    transport's id that is stored - not a marker, not a truthy stand-in."""
    app, srv = _app(tmp_path)
    try:
        asyncio.run(asyncio.wait_for(
            app.handle({"text": "hi", "message_id": 7}), 30))
        rows = _said(app)
        assert rows, "no said row to check"
        # FakeTG.send answers the number of sends so far, which is its id
        assert rows[0]["mid"] == str(len(app.tg.sent)), (
            rows[0]["mid"], app.tg.sent)
    finally:
        srv.stop()
