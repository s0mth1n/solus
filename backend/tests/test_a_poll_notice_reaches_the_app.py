"""The app leg of a notice is an event type the app has (#295, 12-21).

`_poll_say` exists so a line about a dead channel does not need that channel:
it goes into the app's own history first. It emitted "notice", which is not
in appapi.EVENT_TYPES, so `emit` raised ValueError every time and the leg
delivered nothing - the log line within minutes of each boot was
{"event": "poll_notice_in_app_failed", "err": "ValueError"}. With Telegram
disabled the notice had nowhere at all to go.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402

from stick.appapi import AppAPI, EVENT_TYPES  # noqa: E402

LINE = "The Telegram poller stopped and I started it again."


def test_a_poll_notice_lands_in_the_app_when_telegram_is_off(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": [], "quick": []})
    api = AppAPI(app.store, str(app.cfg.data_dir), on_message=lambda i: None,
                 token="tok", port=0)

    async def go():
        app.appapi = api
        app.tg = None                  # Telegram off: the app leg is all there is
        await app._poll_say(LINE)
        rows = app.store.db.execute(
            "SELECT type, payload FROM app_outbox").fetchall()
        got = [(r["type"], r["payload"]) for r in rows]
        assert got, "the notice reached nothing at all"
        assert any(LINE in p for _t, p in got), got
        assert all(t in EVENT_TYPES for t, _p in got), got
    run(asyncio.wait_for(go(), timeout=20))
    srv.stop()
