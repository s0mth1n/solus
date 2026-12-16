"""The approval card: what it says, when it stops being tappable, and that an
ignored one is mentioned once. Driven through the real app with a fake clock.
"""
import asyncio
import time as _time
from datetime import datetime

from solus import agent as ag
from solus import brief
from test_core import make_app

TZ = None


def _app(tmp_path, monkeypatch):
    global TZ
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}]})
    TZ = app._local_now().tzinfo
    return app, srv


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=30))


def test_a_spend_card_names_the_amount_and_the_target(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    line = app._card_sentence("checkout", "spend", "4,850 rupees",
                              "shop.example")
    assert line == "Spend 4,850 rupees at shop.example?"
    srv.stop()


def test_a_spend_card_with_no_amount_is_not_sent(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)

    async def go():
        try:
            await app._ask_approval(1, "pay --amount ?", "", label="checkout",
                                    kind="spend", needs=("amount",))
            return "sent"
        except ag.ApprovalIncomplete as e:
            return f"refused:{e.missing}"
    assert _run(go()) == "refused:amount"
    assert app.tg.sent == []          # nothing reached him
    srv.stop()


def test_a_workers_own_words_are_carried_not_summarised(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    wants = ("send the fare comparison PDF to Suresh on WhatsApp, the one "
             "with the 4,850 rupee option")
    assert app._card_sentence("x", "send", "", "", wants=wants) == wants
    srv.stop()


def test_a_card_expires_and_nothing_happens(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    app.cfg.approval_ttl_minutes = 30
    done = {"edits": []}

    async def edit(mid, text, **kw):
        done["edits"].append(text)
    app.tg.edit_message = edit

    async def go():
        task = asyncio.create_task(app._ask_approval(
            1, "rm -rf /tmp/x", "", label="clean up", kind="command"))
        await asyncio.sleep(0.2)
        tid = list(app.pending_approvals)[0]
        app.pending_approvals[tid]["expires"] = _time.time() - 60
        await app._callback({"callback_id": "c1", "data": f"ap:{tid}",
                             "message_id": 5})
        done["granted"] = app.pending_approvals.get(tid, {}).get("granted")
        task.cancel()
    _run(go())
    assert any("expired" in t and "Nothing happened" in t
               for t in done["edits"]), done["edits"]
    assert done["granted"] is not True
    srv.stop()


def test_an_ignored_card_is_mentioned_once(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    app.pending_approvals[99] = {"summary": "pay 4,850 rupees at shop.example",
                                 "answered": False, "granted": False}
    first = brief.build(app)
    assert "Waiting on you:" in first and "4,850" in first
    second = brief.build(app)
    assert "Waiting on you:" not in second      # said once, never again
    srv.stop()
