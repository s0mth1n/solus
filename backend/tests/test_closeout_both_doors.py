"""Closing a receipt on both doors.

Telegram edits the line he is already reading. The Cloud API has no edit -
one operation, POST /messages - so WhatsApp says only what the line gained:
"Researching that now" becomes one short "Done.", never the whole line
again (12-16).
"""

import asyncio
import json

from test_core import make_app
from test_whatsapp import creds
from stick import whatsapp as wa
from stick.telegram import Telegram

ACK = "Researching that now"


class RecordingTG(Telegram):
    def __init__(self):
        super().__init__("tok", [1])
        self.calls = []

    async def _post(self, method, **kw):
        self.calls.append((method, kw.get("json") or kw.get("data") or {}))
        return {"message_id": 1}


def _wa(app, monkeypatch):
    ch = wa.WhatsApp(creds(), app.store)
    ch.to = "919000000001"
    bodies = []

    async def post(payload):
        bodies.append(payload.get("text", {}).get("body", ""))
        return {"messages": [{"id": str(len(bodies))}]}

    monkeypatch.setattr(ch, "_post", post)
    return ch, bodies


def test_telegram_edits_the_line_in_place(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {})
    try:
        tg = RecordingTG()
        asyncio.run(tg.edit_message(5, f"{ACK} - done."))
        methods = [m for m, _ in tg.calls]
        assert methods == ["editMessageText"], methods
        payload = tg.calls[0][1]
        assert str(payload.get("message_id")) == "5"
        assert "done" in payload.get("text", "")
    finally:
        srv.stop()


def test_whatsapp_says_only_what_the_line_gained(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {})
    try:
        ch, bodies = _wa(app, monkeypatch)
        mid = asyncio.run(ch.send(ACK))
        assert bodies == [ACK], bodies
        assert asyncio.run(ch.edit_message(mid, f"{ACK} - done.")) is not None
        assert bodies[1] == "Done.", bodies      # short, not the line again
        # nothing new to say: no message at all
        assert asyncio.run(ch.edit_message(mid, ACK)) is None
        assert len(bodies) == 2, bodies
    finally:
        srv.stop()


def test_a_rewrite_that_is_not_a_closeout_still_goes_whole(tmp_path,
                                                           monkeypatch):
    app, srv = make_app(tmp_path, {})
    try:
        ch, bodies = _wa(app, monkeypatch)
        mid = asyncio.run(ch.send(ACK))
        asyncio.run(ch.edit_message(mid, "Researching flights, not trains."))
        assert bodies[-1] == "Researching flights, not trains.", bodies
    finally:
        srv.stop()


def test_the_closeout_end_to_end_edits_on_telegram_and_says_done_on_whatsapp(
        tmp_path, monkeypatch):
    """The real code path: `_milestone_close` over the channel wrapper."""
    app, srv = make_app(tmp_path, {})
    try:
        tg = RecordingTG()
        app.tg = tg
        for tid in (7,):
            # the progress line is one record now (main 12-17): the line, the
            # message it lives in and its name, written together
            app.store.kv_set(f"milestone_rec:{tid}",
                             json.dumps({"line": ACK, "name": ACK,
                                         "mid": "41"}))
        asyncio.run(app._milestone_close(7, "done"))
        methods = [m for m, _ in tg.calls]
        assert methods == ["editMessageText"], methods
        assert str(tg.calls[0][1].get("message_id")) == "41"

        ch, bodies = _wa(app, monkeypatch)
        app.tg = wa.ChannelTG(tg, ch, default="whatsapp",
                              default_of=lambda: "whatsapp")
        # the ack really went out on this channel first: that is the line
        # the closeout is editing
        ack_mid = asyncio.run(ch.send(ACK))
        bodies.clear()
        # one record now (main 12-17): line, name and the message it lives in
        app.store.kv_set("milestone_rec:8",
                         json.dumps({"line": ACK, "name": ACK,
                                     "mid": str(ack_mid)}))
        asyncio.run(app._milestone_close(8, "done"))
        assert bodies == ["Done."], bodies
        assert [m for m, _ in tg.calls] == ["editMessageText"], (
            "the whatsapp closeout must not touch telegram")
    finally:
        srv.stop()
