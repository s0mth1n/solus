"""The receipt, the work, the answer: the order he reads on WhatsApp.

Telegram can edit, so a receipt there is a line that changes in place.
WhatsApp cannot edit, so every change is a new message and the order is
all he has: one receipt for a burst, the answer after it, and a done line
only when there is no answer to close the receipt (12-16).
"""

import asyncio

from test_core import make_app, run
from test_whatsapp import creds
from solus import whatsapp as wa
from solus.telegram import Telegram

RECEIPT = "Researching that now."
NO_ANSWER = "I couldn't find a reliable answer"


class RecTG(Telegram):
    def __init__(self):
        super().__init__("tok", [1])
        self.calls = []

    async def _post(self, method, **kw):
        self.calls.append((method, kw.get("json") or kw.get("data") or {}))
        return {"message_id": 1}


def _wire(app, monkeypatch):
    ch = wa.WhatsApp(creds(), app.store)
    ch.to = "919000000001"
    bodies = []

    async def post(payload):
        bodies.append(payload.get("text", {}).get("body", ""))
        return {"messages": [{"id": str(len(bodies))}]}

    monkeypatch.setattr(ch, "_post", post)
    tg = RecTG()
    app.tg = wa.ChannelTG(tg, ch, default="whatsapp",
                          default_of=lambda: "whatsapp")
    return tg, ch, bodies


def _burst(app, bodies):
    async def go():
        await app._route({"text": "research laptops", "message_id": 1})
        await asyncio.sleep(0.05)
        await app._route({"text": "under 60k", "message_id": 2})
        await asyncio.sleep(0.05)
        await app._route({"text": "pick one", "message_id": 3})

        async def wait(pred, tries=400):
            for _ in range(tries):
                if pred():
                    return True
                await asyncio.sleep(0.05)
            return False

        return await wait(lambda: any("Acer" in b or NO_ANSWER in b
                                      for b in bodies))

    return go


def test_a_burst_gets_one_receipt_and_the_answer_closes_it(tmp_path,
                                                           monkeypatch):
    app, srv = make_app(tmp_path, {
        "front": [{"tool_calls": [("delegate_task", {
            "title": "laptops", "brief": "research laptops"})]},
            {"content": "on it"},
            {"content": "Acer Swift 3 is the pick."}],
        "worker": [{"delay": 0.8, "content": "Acer Swift 3.\nSTATUS: DONE"}]})
    app.cfg.burst_debounce = 0.4
    app.cfg.chain_hold = 0.4
    tg, ch, bodies = _wire(app, monkeypatch)
    try:
        go = _burst(app, bodies)
        run(asyncio.wait_for(go(), timeout=60))
        receipts = [b for b in bodies if b.startswith("Researching that now")]
        assert len(receipts) == 1, bodies          # never two receipts
        # the answer follows the receipt, and nothing marks the run done
        assert bodies.index(receipts[0]) < len(bodies) - 1, bodies
        closes = [b for b in bodies if b.strip().lower() in ("done.",
                                                             "no answer.")]
        assert not closes, ("a close line landed on a run that answered",
                            bodies)
        assert not tg.calls, "the whatsapp turn touched telegram"
    finally:
        srv.stop()


def test_a_run_with_no_answer_closes_the_receipt_in_one_short_line(
        tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {
        "front": [{"tool_calls": [("delegate_task", {
            "title": "laptops", "brief": "research laptops"})]},
            {"content": "on it"},
            {"content": NO_ANSWER + " for that."}],
        "worker": [{"delay": 0.4, "content": NO_ANSWER + " for that.\n"
                                                 "STATUS: DONE"}]})
    app.cfg.burst_debounce = 0.4
    app.cfg.chain_hold = 0.4
    tg, ch, bodies = _wire(app, monkeypatch)
    try:
        go = _burst(app, bodies)
        run(asyncio.wait_for(go(), timeout=60))
        # THE ACK PROMISES ATTENTION, NOT A RESULT (12-19): the receipt is
        # the line that says it is looking, and the answer closes it.
        assert len([b for b in bodies
                    if b.startswith("Researching that now")]) == 1, bodies
        assert not any("I'll send you the result" in b for b in bodies), bodies
        closes = [b for b in bodies if b.strip().lower() == "no answer."]
        assert closes, bodies
        assert bodies.index(closes[0]) > bodies.index(
            next(b for b in bodies if "Researching that now" in b)), bodies
    finally:
        srv.stop()
