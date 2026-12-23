"""A line handed over from the outbox belongs in the record too.

Everything he is told leaves through the funnel, which writes the assistant
row. A queued line is handed over by _deliver_item straight to the wire, so a
message he received hours late had no row at all - the log-that-lies from the
other side of the send.
"""
import asyncio

from test_core import make_app
from stick import telegram as T


def _rows(app):
    return [r["content"] for r in app.store.db.execute(
        "SELECT content FROM messages WHERE role='assistant'").fetchall()]


def test_a_line_from_the_outbox_is_in_the_record(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {})
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    tg.chat_id = 1
    state = {"ok": False, "n": 0}

    async def post_quiet(method, **kw):
        if not state["ok"]:
            return None
        state["n"] += 1
        return {"message_id": 900 + state["n"]}

    monkeypatch.setattr(tg, "_post_quiet", post_quiet)
    try:
        asyncio.run(tg.send("the answer he waited for"))
        assert tg._outbox, "the refused line was not kept for a later retry"
        assert not any("answer he waited for" in (c or "").lower()
                       for c in _rows(app)), _rows(app)
        state["ok"] = True
        asyncio.run(tg.send("a later line that goes"))   # flushes the outbox
        rows = _rows(app)
        hits = [c for c in rows if "answer he waited for" in (c or "").lower()]
        assert len(hits) == 1, rows
    finally:
        srv.stop()
