"""A proactive notice the app took is recorded, and carries no invented id.

The reply path was covered by three tests; this is the other half of the funnel.
A notice nobody asked for leaves by send_proactive, and on an app-only host that
answers 0 - no chat, no id - so the record was skipped for every boot notice,
every watch line and every morning brief. Gate 6 named it: the idless half of
the proactive branch was gated by reading, not by a test.
"""
import asyncio

from test_core import make_app
from solus.telegram import NullTG


def _said(app):
    return [dict(r) for r in app.store.db.execute(
        "SELECT mid, text FROM said ORDER BY id").fetchall()]


def _assistant_rows(app):
    return [r["content"] for r in app.store.db.execute(
        "SELECT content FROM messages WHERE role='assistant'").fetchall()]


def test_a_proactive_notice_on_an_app_only_host_is_recorded(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.tg = NullTG()
    try:
        asyncio.run(asyncio.wait_for(
            app._say("I restarted and the report finished.", proactive=True),
            30))
        assert _assistant_rows(app), "the notice left no row at all"
        rows = _said(app)
        assert len(rows) == 1, rows
        assert rows[0]["mid"] is None, (
            "the notice recorded an id this transport never gave: %r"
            % (rows[0]["mid"],))
    finally:
        srv.stop()


def test_a_proactive_notice_on_telegram_is_recorded_too(tmp_path):
    """The guard: where there is a chat, a notice still leaves its row. A change
    that makes the idless half true everywhere must not stop this one."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    try:
        asyncio.run(asyncio.wait_for(
            app._say("I restarted and the report finished.", proactive=True),
            30))
        rows = _said(app)
        assert len(rows) == 1, rows
        assert _assistant_rows(app)
    finally:
        srv.stop()
