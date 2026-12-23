"""A queued message and time: what the channel being down for hours means.

An answer that arrives six hours late reads as the product being confused
about what time it is, so age is a rule of its own: a message that is late
says so, and one that is too old is not sent at all - it is said in one line
that names its age, and the ledger records why (12-16).
"""

import asyncio

import pytest

from test_core import make_app
from test_whatsapp import creds
from stick import telegram as T
from stick import whatsapp as W

T0 = 1_000_000.0


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(T.time, "time", c)

    async def _sleep(_s):
        return None
    monkeypatch.setattr(asyncio, "sleep", _sleep)
    return c


def _tg(app, monkeypatch, clock):
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    state = {"down": True, "sent": []}

    async def post(method, **kw):
        if state["down"]:
            raise RuntimeError("network down")
        body = kw.get("json") or kw.get("data") or {}
        state["sent"].append(body.get("text", ""))
        return {"message_id": len(state["sent"])}

    monkeypatch.setattr(tg, "_post", post)
    return tg, state


def _down_for(tg, clock, seconds):
    while clock.now < T0 + seconds:
        clock.now += 60.0
        asyncio.run(tg._flush_outbox())


def _back(tg, clock, minutes=10):
    for _ in range(minutes):
        clock.now += 60.0
        asyncio.run(tg._flush_outbox())


def test_ten_minutes_down_arrives_and_says_it_is_late(tmp_path, monkeypatch,
                                                      clock):
    app, srv = make_app(tmp_path, {})
    try:
        tg, state = _tg(app, monkeypatch, clock)
        asyncio.run(tg.send("the answer he waited for"))
        _down_for(tg, clock, 600)
        state["down"] = False
        _back(tg, clock)
        joined = " ".join(state["sent"]).lower()
        assert "the answer he waited for" in joined, state["sent"]
        assert "ready 17 minutes ago" in joined, state["sent"]
        assert "out of date" in joined, state["sent"]
    finally:
        srv.stop()


def test_an_hour_down_is_not_sent_and_the_line_names_its_age(tmp_path,
                                                             monkeypatch,
                                                             clock):
    app, srv = make_app(tmp_path, {})
    try:
        tg, state = _tg(app, monkeypatch, clock)
        asyncio.run(tg.send("the answer he waited for"))
        _down_for(tg, clock, 3600)
        state["down"] = False
        _back(tg, clock)
        joined = " ".join(state["sent"]).lower()
        assert not [t for t in state["sent"]
                    if t.strip().lower() == "the answer he waited for"], (
            "it sent the stale answer itself", state["sent"])
        assert "went stale and were not sent" in joined, state["sent"]
        rows = tg.deliveries()
        # recoverable, not dead: only the boot sweep may abandon it (12-16)
        # THE ROW FOR THE ANSWER, NOT THE NEWEST ROW (12-18). This used to read
        # rows[0], which is whichever row was written last: once the product
        # says "1 answer(s) went stale and were not sent" - the honest line -
        # that notice is the newest row and the assertion could never hold. The
        # row under test is the answer's own row, found by its summary.
        mine = [r for r in rows if r["summary"] == "The answer he waited for"]
        assert len(mine) == 1, rows
        assert mine[0]["state"] == "stale", mine
        assert "too old" in (mine[0]["error"] or ""), mine
        # and the notice that says so did go out
        assert any("went stale and were not sent" in r["summary"] for r in rows), rows
    finally:
        srv.stop()


def test_six_hours_down_is_the_same_with_the_age_in_hours(tmp_path,
                                                          monkeypatch, clock):
    app, srv = make_app(tmp_path, {})
    try:
        tg, state = _tg(app, monkeypatch, clock)
        asyncio.run(tg.send("the answer he waited for"))
        _down_for(tg, clock, 6 * 3600)
        state["down"] = False
        _back(tg, clock)
        joined = " ".join(state["sent"]).lower()
        assert not [t for t in state["sent"]
                    if t.strip().lower() == "the answer he waited for"], (
            "it sent the stale answer itself", state["sent"])
        # it is dropped as soon as it is over the hour, not six hours
        # later, and the line names the age it actually reached
        assert "went stale and were not sent" in joined, state["sent"]
        assert "didn't get through" not in joined, state["sent"]
        stale = [r for r in tg.deliveries() if r["state"] == "stale"]
        assert len(stale) == 1 and "too old" in str(stale[0]), tg.deliveries()
    finally:
        srv.stop()


def test_whatsapp_keeps_the_same_rule(tmp_path, monkeypatch, clock):
    app, srv = make_app(tmp_path, {})
    try:
        ch = W.WhatsApp(creds(), app.store)
        ch.to = "919000000001"
        state = {"down": True, "sent": []}

        async def post(payload):
            if state["down"]:
                raise RuntimeError("graph 500")
            state["sent"].append(payload.get("text", {}).get("body", ""))
            return {"messages": [{"id": str(len(state["sent"]))}]}

        monkeypatch.setattr(ch, "_post", post)
        asyncio.run(ch.send("the answer he waited for"))
        _down_for(ch, clock, 3600)
        state["down"] = False
        _back(ch, clock)
        joined = " ".join(state["sent"]).lower()
        assert not [t for t in state["sent"]
                    if t.strip().lower() == "the answer he waited for"], (
            "it sent the stale answer itself", state["sent"])
        assert "went stale and were not sent" in joined, state["sent"]
        # the newest row is now the recovery line's own row (every send has
        # one), so the stale row is found by what it says, not by its index
        stale = [r for r in ch.deliveries(limit=20)
                 if str(r.get("summary") or "").lower().startswith(
                     "the answer he waited for")]
        assert stale and stale[0]["state"] == "stale", ch.deliveries(limit=20)
    finally:
        srv.stop()


def test_a_preamble_never_travels_without_its_message(tmp_path, monkeypatch,
                                                      clock):
    """A promise with nothing behind it is worse than silence.

    Live on the box (12-18): "One message didn't get through earlier. Here it
    is:" went out as its own message, the queued message then failed or was
    dropped, and he was told a thing existed and given nothing - once per flush
    pass, because the flag is set again each time. The late note had the same
    shape. Both are preambles to a message, so they now ride in that message's
    own send: either the preamble and the message arrive together, or neither
    does.
    """
    app, srv = make_app(tmp_path, {})
    try:
        tg, state = _tg(app, monkeypatch, clock)
        asyncio.run(tg.send("the answer he waited for"))
        _down_for(tg, clock, 600)
        state["down"] = False
        _back(tg, clock)
        for text in state["sent"]:
            low = text.lower()
            if "here it is" in low or "may be out of date" in low:
                assert "the answer he waited for" in low, state["sent"]
    finally:
        srv.stop()
