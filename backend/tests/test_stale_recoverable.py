"""Too old to send is not the same as dead.

The age rule used to kill a queued message: the row went dead, the notice
that was meant to explain it was itself a send on the same budget, and a
long outage ended with the answer gone and nothing said. A stale row is
recoverable, and only the boot sweep - the one moment that knows the outage
ended - may abandon it (12-16).
"""

import asyncio
import time

from test_core import make_app
from stick import telegram as T
from stick.store import Store


def test_an_old_message_is_stale_not_dead(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {})
    try:
        tg = T.Telegram(token="t", allowed_users=[1], store=app.store)

        async def down(method, **kw):
            raise RuntimeError("network down")
        monkeypatch.setattr(tg, "_post", down)
        asyncio.run(tg.send("the answer he waited for"))
        tg._outbox[0]["queued_at"] = time.time() - T.OUTBOX_STALE - 60
        asyncio.run(tg._flush_outbox(force=True))
        rows = tg.deliveries()
        assert [r["state"] for r in rows if r["kind"] == "text"], rows
        assert not [r for r in rows if r["state"] == "dead"], rows
        stale = [r for r in rows if r["state"] == "stale"]
        assert len(stale) == 1, rows
        assert "too old" in (stale[0]["error"] or ""), rows
    finally:
        srv.stop()


def test_a_boot_leaves_a_recent_stale_row_alone(tmp_path):
    st = Store(str(tmp_path))
    did = st.delivery_add("telegram", "text", "an answer he never got")
    st.delivery_stale(did, "too old")
    tg = T.Telegram(token="t", allowed_users=[1], store=st)   # a boot
    row = [r for r in tg.deliveries() if r["id"] == did][0]
    assert row["state"] == "stale", row


def test_a_boot_abandons_a_stale_row_past_the_window(tmp_path):
    """Recoverable is not forever: past the window the sweep is the one
    thing allowed to abandon, and it says so in the record."""
    st = Store(str(tmp_path))
    did = st.delivery_add("telegram", "text", "an answer he never got")
    st.delivery_stale(did, "too old")
    st.db.execute("UPDATE delivery SET ts=? WHERE id=?",
                  (time.time() - T.OUTBOX_ABANDON - 60, did))
    st.db.commit()
    tg = T.Telegram(token="t", allowed_users=[1], store=st)   # a boot
    row = [r for r in tg.deliveries() if r["id"] == did][0]
    assert row["state"] == "dead", row
    assert "abandoned at boot" in (row["error"] or ""), row
