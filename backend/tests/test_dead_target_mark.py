"""A dead target costs one attempt, not a retry budget.

Measured before this: a permanent failure ("403 chat not found") spent nine
HTTP calls to settle the row, and the next message to the same address spent
six more and landed as pending - because target_dead() was only ever read
inside _mark_dead, never at the send. The mark is only worth having if the
send path asks (12-16).
"""

import asyncio

from test_core import make_app
from solus import telegram as T


def _tg(tmp_path, monkeypatch, error, calls):
    app, srv = make_app(tmp_path, {})
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)

    async def post(method, **kw):
        calls.append(kw.get("json", {}).get("text"))
        raise RuntimeError(error)
    monkeypatch.setattr(tg, "_post", post)
    return tg, srv


def test_a_marked_target_costs_one_call_not_the_retry_budget(
        tmp_path, monkeypatch):
    calls = []
    tg, srv = _tg(tmp_path, monkeypatch, "403 chat not found", calls)
    try:
        asyncio.run(tg.send("first answer"))
        assert tg.target_dead(), "the mark was not recorded"
        calls.clear()
        asyncio.run(tg.send("second answer"))
        # one attempt, plus the plain-text fallback: two calls, where it
        # used to be six. No retry budget is spent on a known-dead target.
        assert len(calls) <= 2, calls
    finally:
        srv.stop()


def test_an_automatic_flush_never_retries_a_marked_target(
        tmp_path, monkeypatch):
    calls = []
    tg, srv = _tg(tmp_path, monkeypatch, "403 chat not found", calls)
    try:
        asyncio.run(tg.send("first answer"))
        assert tg.target_dead()
        calls.clear()
        asyncio.run(tg._flush_outbox(force=True))
        assert calls == [], calls
        # what was queued is recorded as dead with the reason, not left
        # pending forever and not silently dropped
        dead = [r for r in tg.deliveries() if r["state"] == "dead"]
        assert len(dead) == 1, tg.deliveries()
        assert "dead target" in (dead[0]["error"] or ""), dead
    finally:
        srv.stop()


def test_a_successful_send_clears_the_mark(tmp_path, monkeypatch):
    calls = []
    tg, srv = _tg(tmp_path, monkeypatch, "403 chat not found", calls)
    try:
        asyncio.run(tg.send("first answer"))
        assert tg.target_dead()
        async def ok(method, **kw):
            calls.append(kw.get("json", {}).get("text"))
            return {"message_id": 1}
        monkeypatch.setattr(tg, "_post", ok)
        asyncio.run(tg.send("after he unblocked the bot"))
        assert not tg.target_dead(), "the mark outlived a working send"
    finally:
        srv.stop()


def test_a_failure_after_the_mark_marks_it_again(tmp_path, monkeypatch):
    calls = []
    tg, srv = _tg(tmp_path, monkeypatch, "403 chat not found", calls)
    try:
        asyncio.run(tg.send("first answer"))
        assert tg.target_dead()
        tg._clear_dead_target()
        asyncio.run(tg.send("second answer"))     # one call, same failure
        assert tg.target_dead(), "a re-probe that failed did not re-mark"
        assert len([c for c in calls if c]) >= 1
    finally:
        srv.stop()


def test_a_flood_is_not_mistaken_for_a_dead_address(tmp_path, monkeypatch):
    """The commit says a 429 never marks a target dead. Pin it: widen
    _maybe_mark_dead to mark on any error and this fails (12-16)."""
    calls = []
    tg, srv = _tg(tmp_path, monkeypatch,
                  "429 Too Many Requests: retry after 12", calls)
    try:
        assert T.classify_send_error("429 Too Many Requests: retry after 12")[0] \
            == "flood"
        marked = tg._maybe_mark_dead("429 Too Many Requests: retry after 12")
        assert marked is False, "a flood was marked as a dead target"
        assert not tg.target_dead(), "a flood marked the target dead"
        asyncio.run(tg.send("the answer"))
        assert not tg.target_dead(), "a flood marked the target dead"
    finally:
        srv.stop()
