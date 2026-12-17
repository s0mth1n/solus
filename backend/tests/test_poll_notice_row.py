"""A poll notice that never went out leaves no row (main 12-17).

_poll_say sent first and wrote the row after, so the funnel's drop had
already run and found nothing: a refused notice left a row claiming he was
told. The row now goes first, which is the shape the other sixty-nine sites
have, and the drop takes it back when the send fails.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402
from solus.agent import CHAT_SESSION  # noqa: E402


def _rows(app, text):
    return app.store.db.execute(
        "SELECT id FROM messages WHERE session=? AND role='assistant'"
        " AND content=?", (CHAT_SESSION, text)).fetchall()


def test_a_refused_poll_notice_leaves_no_row_and_one_that_went_leaves_one(
        tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})

    async def go():
        line = "The poller stopped and I started it again."

        async def _refuse(t, reply_to=None, buttons=None, chat_id=None):
            return None

        app.tg.send = _refuse
        await app._poll_say(line)
        assert not _rows(app, line), (
            "a refused poll notice left a row claiming he was told")

        # the control: delivered, exactly one row
        app.tg.send = type(app.tg).send.__get__(app.tg, type(app.tg))
        await app._poll_say(line)
        assert len(_rows(app, line)) == 1, _rows(app, line)
    run(asyncio.wait_for(go(), timeout=20))
    srv.stop()


def test_no_tg_means_no_row(tmp_path):
    """No transport is not a delivery: a notice with nowhere to go leaves no
    row claiming it arrived."""
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})

    async def go():
        line = "Nothing to send this to."
        app.tg = None
        await app._poll_say(line)
        assert not _rows(app, line), _rows(app, line)
    run(asyncio.wait_for(go(), timeout=20))
    srv.stop()
