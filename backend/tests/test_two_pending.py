"""A bare yes when two things are waiting.

Measured on main 7001d6a0 before this row: with a card live and an offer
pending, "yes" approved the CARD whichever of the two was newer - the offer
was never mentioned and kept waiting. That is the one mistake he cannot see:
he was promised a rerun, he said yes, and the rerun never came while a
command he had half-forgotten ran instead.

The rule: one thing waiting is unambiguous and acts. Two things waiting of
the same kind ask which. Two things waiting of different kinds - a card and
a job - ask too, naming both, and act on neither until he picks.
"""
import asyncio
import json
import time

from test_core import make_app, run


def _app(tmp_path, front=4):
    return make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * front,
                               "worker": [{"content": "done"}] * 4})


def _offer_app(tmp_path):
    app, srv = _app(tmp_path)
    tid = app.store.task_create(
        "One-page monsoon history PDF",
        "Write a one-page history of the monsoon in India as a PDF", 1)
    app.store.task_finish(tid, "interrupted", "restart", [])
    app.store.kv_set("rerun_offer", json.dumps([tid]))
    app.store.kv_set("rerun_offer_ts", str(time.time()))
    return app, srv, tid


def _card(app):
    return asyncio.create_task(app._ask_approval(1, "cmd-0", "",
                                                label="card-0",
                                                kind="command"))


def _send(app, text, mid):
    run(app.handle({"text": text, "message_id": mid}))
    run(asyncio.sleep(0.4))


def _said(app):
    return [t for k, t in app.tg.sent if k == "text"]


def _card_live(app):
    return [v for v in app.pending_approvals.values()
            if not v.get("answered") and not v.get("granted")]


def test_a_card_and_a_job_ask_instead_of_guessing(tmp_path):
    app, srv, _ = _offer_app(tmp_path)

    async def go():
        card = _card(app)
        await asyncio.sleep(0.2)
        await app.handle({"text": "yes", "message_id": 920})
        await asyncio.sleep(0.4)
        card.cancel()
    run(go())
    srv.stop()
    said = _said(app)
    line = said[-1]
    assert "Two things are waiting" in line, said
    assert "the card to cmd-0" in line, said      # the card is named
    assert "One-page monsoon history PDF" in line, said   # the job is named
    # neither acted on: the card is not approved and the job still waits
    assert not any("Approved by your reply" in t for t in said), said
    assert json.loads(app.store.kv_get("rerun_offer", "[]")), \
        "the rerun was consumed without being picked"


def test_picking_the_job_runs_it_and_leaves_the_card(tmp_path):
    app, srv, _ = _offer_app(tmp_path)

    async def go():
        card = _card(app)
        await asyncio.sleep(0.2)
        await app.handle({"text": "yes", "message_id": 921})
        await asyncio.sleep(0.3)
        await app.handle({"text": "yes 2", "message_id": 922})
        await asyncio.sleep(0.4)
        card.cancel()
    run(go())
    srv.stop()
    titles = [t["title"] for t in app.store.tasks()]
    assert sum("monsoon" in t.lower() for t in titles) == 2, titles
    assert app.store.kv_get("rerun_offer", "[]") == "[]"
    assert not any("Approved by your reply" in t for t in _said(app)), _said(app)


def test_picking_the_card_approves_it_and_leaves_the_job(tmp_path):
    app, srv, _ = _offer_app(tmp_path)

    async def go():
        card = _card(app)
        await asyncio.sleep(0.2)
        await app.handle({"text": "yes", "message_id": 923})
        await asyncio.sleep(0.3)
        await app.handle({"text": "yes 1", "message_id": 924})
        await asyncio.sleep(0.4)
        card.cancel()
    run(go())
    srv.stop()
    assert any("Approved by your reply" in t for t in _said(app)), _said(app)
    assert json.loads(app.store.kv_get("rerun_offer", "[]")), \
        "approving the card consumed the job he was offered"


def test_two_cards_still_ask_which_one(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        a = asyncio.create_task(app._ask_approval(
            1, "cmd-a", "", label="first", kind="command"))
        await asyncio.sleep(0.2)
        b = asyncio.create_task(app._ask_approval(
            2, "cmd-b", "", label="second", kind="command"))
        await asyncio.sleep(0.2)
        await app.handle({"text": "yes", "message_id": 925})
        await asyncio.sleep(0.4)
        a.cancel()
        b.cancel()
    run(go())
    srv.stop()
    assert any("Which one?" in t for t in _said(app)), _said(app)


def test_one_card_alone_is_approved(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        card = _card(app)
        await asyncio.sleep(0.2)
        await app.handle({"text": "yes", "message_id": 926})
        await asyncio.sleep(0.4)
        card.cancel()
    run(go())
    srv.stop()
    assert any("Approved by your reply" in t for t in _said(app)), _said(app)
    assert not any("Two things are waiting" in t for t in _said(app)), _said(app)
