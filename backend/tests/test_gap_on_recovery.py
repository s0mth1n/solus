"""One line when the channel is back, not one per message.

A per-message notice is another send on the same dead channel, so in a long
outage it dies too and the gap is never mentioned - which is the silence
that makes him stop trusting the box. On recovery he hears once: there is a
gap, how many, and what they opened with (12-16).
"""

import asyncio
import time

from test_core import make_app
from solus import telegram as T


def _tg(tmp_path, monkeypatch, up):
    app, srv = make_app(tmp_path, {})
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    state = {"sent": []}

    async def post(method, **kw):
        if not up["ok"]:
            raise RuntimeError("network down")
        body = kw.get("json") or {}
        state["sent"].append(str(body.get("text") or ""))
        return {"message_id": len(state["sent"])}
    monkeypatch.setattr(tg, "_post", post)
    return tg, state, srv


def test_one_line_names_the_gap_and_what_it_opened_with(tmp_path, monkeypatch):
    up = {"ok": False}
    tg, state, srv = _tg(tmp_path, monkeypatch, up)
    try:
        asyncio.run(tg.send("the answer he waited for"))
        tg._outbox[0]["queued_at"] = time.time() - T.OUTBOX_STALE - 60
        asyncio.run(tg._flush_outbox(force=True))       # it goes stale
        assert not state["sent"], state["sent"]
        up["ok"] = True                                  # the channel is back
        tg._gap_checked = 0.0
        asyncio.run(tg._flush_outbox(force=True))
        joined = " ".join(state["sent"]).lower()
        assert "went stale" in joined, state["sent"]
        assert "1 answer" in joined, state["sent"]
        assert "the answer he waited for" in joined, state["sent"]
    finally:
        srv.stop()


def test_it_is_said_once_not_every_pass(tmp_path, monkeypatch):
    up = {"ok": False}
    tg, state, srv = _tg(tmp_path, monkeypatch, up)
    try:
        asyncio.run(tg.send("the answer he waited for"))
        tg._outbox[0]["queued_at"] = time.time() - T.OUTBOX_STALE - 60
        asyncio.run(tg._flush_outbox(force=True))
        up["ok"] = True
        for _ in range(3):
            tg._gap_checked = 0.0          # a later boot must not repeat it
            asyncio.run(tg._flush_outbox(force=True))
        said = [t for t in state["sent"] if "went stale" in t.lower()]
        assert len(said) == 1, state["sent"]
    finally:
        srv.stop()


def test_nothing_is_said_when_nothing_was_lost(tmp_path, monkeypatch):
    up = {"ok": True}
    tg, state, srv = _tg(tmp_path, monkeypatch, up)
    try:
        tg._gap_checked = 0.0
        asyncio.run(tg._flush_outbox(force=True))
        assert not state["sent"], state["sent"]
    finally:
        srv.stop()
