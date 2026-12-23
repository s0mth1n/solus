"""A long job's result must not be born stale.

Age is measured from when a message was queued, never from a timestamp the
work carried. A job that ran ninety minutes produces a result that is new
the moment it is queued; if the check read the job's own clock, he would
wait ninety minutes and be told his answer was too old to send (12-16).
"""

import asyncio

import pytest

from test_core import make_app
from stick import telegram as T
from stick import whatsapp as W

T0 = 1_000_000.0
NINETY = 90 * 60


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


def _run(tmp_path, monkeypatch, clock, items, up=True):
    app, srv = make_app(tmp_path, {})
    try:
        tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
        state = {"sent": []}

        async def post(method, **kw):
            if not up:
                raise RuntimeError("network down")
            body = kw.get("json") or kw.get("data") or {}
            state["sent"].append(body.get("text", ""))
            return {"message_id": len(state["sent"])}
        monkeypatch.setattr(tg, "_post", post)
        tg._outbox = items
        asyncio.run(tg._flush_outbox(force=True))
        return state["sent"], tg.deliveries()
    finally:
        srv.stop()


def test_a_ninety_minute_jobs_result_is_delivered_and_not_called_old(
        tmp_path, monkeypatch, clock):
    old = T0 - NINETY
    sent, _rows = _run(tmp_path, monkeypatch, clock,
                       [{"kind": "text", "text": "the answer",
                         "queued_at": T0, "ts": old, "created": old,
                         "started": old}])
    assert "the answer" in " ".join(sent), sent
    assert "out of date" not in " ".join(sent).lower(), sent
    assert "not sending it" not in " ".join(sent).lower(), sent


def test_a_file_the_job_produced_is_delivered_too(tmp_path, monkeypatch, clock):
    p = tmp_path / "report.txt"
    p.write_text("the report", encoding="utf-8")
    sent, rows = _run(tmp_path, monkeypatch, clock,
                      [{"kind": "doc", "path": str(p), "name": "report.txt",
                        "queued_at": T0, "ts": T0 - NINETY}])
    assert not [r for r in rows if r["state"] == "dead"], rows
    assert "out of date" not in " ".join(sent).lower(), sent


def test_the_parts_of_one_answer_cannot_be_split_by_age(monkeypatch, clock):
    """The split happens inside one delivery pass, and every overflow part
    is queued through the real _queue, which stamps it with its own time, so
    no part of one answer is born stale (12-16)."""
    long_text = "a sentence that keeps going. " * 2000
    pairs, overflow = T._rendered_split(long_text)
    assert overflow, "the fixture does not split, so this proves nothing"
    tg = T.Telegram(token="t", allowed_users=[1], store=None)
    for part in overflow:
        tg._queue({"kind": "text", "text": part})
    assert len(tg._outbox) == len(overflow)
    for item in tg._outbox:
        assert item.get("queued_at") == T0, item    # its own clock, not the job's
    assert len(pairs) >= 1


def test_an_item_saved_before_queued_at_existed_says_it_may_be_old(
        tmp_path, monkeypatch, clock):
    """An outbox written by an earlier build has no queue time. Unknown age
    is said out loud: it is neither dropped as too old nor passed off as
    fresh (12-16)."""
    sent, rows = _run(tmp_path, monkeypatch, clock,
                      [{"kind": "text", "text": "an old one", "attempts": 3}])
    joined = " ".join(sent).lower()
    assert "an old one" in joined, sent
    assert "may be out of date" in joined, sent
    assert not [r for r in rows if r["state"] == "dead"], rows


def test_whatsapp_measures_the_same_way(tmp_path, monkeypatch, clock):
    monkeypatch.setattr(W.time, "time", clock)
    app, srv = make_app(tmp_path, {})
    try:
        ch = W.WhatsApp({"phone_id": "p", "token": "t"}, app.store)
        ch.to = "919000000001"
        sent = []

        async def post(payload):
            sent.append(str(payload))
            return {"messages": [{"id": "m1"}]}
        monkeypatch.setattr(ch, "_post", post)
        ch._outbox = [{"kind": "text", "text": "the answer",
                       "queued_at": T0, "ts": T0 - NINETY}]
        asyncio.run(ch._flush_outbox(force=True))
        joined = " ".join(sent).lower()
        assert "the answer" in joined, sent
        assert "out of date" not in joined, sent
    finally:
        srv.stop()
