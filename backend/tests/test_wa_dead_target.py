"""A WhatsApp number that is gone is marked, not retried for ever.

The Telegram door has had the mark since 12-16. This side had none: a send
to a number that cannot receive (Meta 131026, "Message Undeliverable") was
classified as nothing at all, so it backed off and retried like an outage,
queued the message as pending, and spent the whole retry budget again on
the next message to the same number. A rate limit is not a dead number and
a dead number is not a rate limit; only the permanent one marks (12-17).
"""

import asyncio

import pytest

from solus import whatsapp as wa
from solus.store import Store

OWNER = "919000000001"
DEAD = "graph 400: [131026] Message Undeliverable"
RATE = "graph 400: [130429] Rate limit hit"


def make(tmp_path, error, calls, wamid="wamid.out"):
    st = Store(str(tmp_path))
    ch = wa.WhatsApp(wa.Credentials(phone_number_id="1", access_token="t",
                                    app_secret="s", verify_token="v",
                                    allowed=[OWNER]), st, port=0)
    ch.to = OWNER

    async def post(payload):
        calls.append(payload.get("text", {}).get("body"))
        if error:
            raise RuntimeError(error)
        return {"messages": [{"id": wamid}]}
    ch._post = post
    return ch, st


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(wa, "SEND_BACKOFF", 0.01)


def run(coro):
    return asyncio.run(coro)


def test_a_number_that_cannot_receive_is_marked_and_the_message_is_dead(
        tmp_path):
    calls = []
    ch, st = make(tmp_path, DEAD, calls)
    run(ch.send("first answer"))
    assert ch.target_dead(), "the mark was not recorded"
    rows = ch.deliveries()
    dead = [r for r in rows if r["state"] == "dead"]
    assert len(dead) == 1, rows
    assert "dead target" in (dead[0]["error"] or ""), dead
    assert "131026" in (dead[0]["error"] or ""), dead
    # not left queued as if it were still coming
    assert [i for i in ch._outbox if not i.get("notice")] == [], ch._outbox


def test_a_rate_limit_never_marks_the_number(tmp_path):
    calls = []
    ch, st = make(tmp_path, RATE, calls)
    run(ch.send("first answer"))
    assert not ch.target_dead(), "a rate limit is not a dead number"
    assert ch.undelivered() >= 1, "a throttled message is kept for the retry"
    assert [r for r in ch.deliveries() if r["state"] == "dead"] == []


def test_a_marked_number_costs_one_attempt_not_the_retry_budget(tmp_path):
    calls = []
    ch, st = make(tmp_path, DEAD, calls)
    run(ch.send("first answer"))
    assert ch.target_dead()
    calls.clear()
    run(ch.send("second answer"))
    # one attempt for the send, one for the line that says it could not be
    # delivered; the budget would have been three and three
    assert len(calls) <= 2, calls


def test_an_automatic_flush_never_retries_a_marked_number(tmp_path):
    calls = []
    ch, st = make(tmp_path, DEAD, calls)
    run(ch.send("first answer"))
    assert ch.target_dead()
    ch._queue("something queued before the number went away")
    calls.clear()
    run(ch._flush_outbox(force=True))
    assert calls == [], calls
    pending = [r for r in ch.deliveries()
               if r["state"] == "pending"
               and "something queued" in str(r.get("summary") or "")]
    assert pending == [], pending
    dead = [r for r in ch.deliveries() if r["state"] == "dead"]
    assert any("dead target" in (r["error"] or "") for r in dead), dead


def test_a_send_that_works_clears_the_mark(tmp_path):
    calls = []
    ch, st = make(tmp_path, DEAD, calls)
    run(ch.send("first answer"))
    assert ch.target_dead()
    ch._post = lambda payload: _ok()
    run(ch.send("second answer"))
    assert not ch.target_dead(), "a number that answers again is not dead"


async def _ok():
    return {"messages": [{"id": "wamid.out"}]}


def test_the_code_is_what_says_permanent():
    class R:
        def __init__(self, obj):
            self._obj = obj

        def json(self):
            return self._obj

        @property
        def text(self):
            return ""
    got = wa._graph_err(R({"error": {"code": 131026,
                                     "message": "Message Undeliverable"}}))
    assert "[131026]" in got and "Undeliverable" in got, got
    # the classifier returns (kind, stated wait) so the door keeps the
    # window the platform named; these assert the kind, and the window
    # where one is stated (12-17)
    assert wa.classify_send_error(got)[0] == "dead"
    assert wa.classify_send_error(DEAD)[0] == "dead"
    assert wa.classify_send_error(RATE)[0] == "flood"
    assert wa.classify_send_error(RATE)[1] == 0.0        # no window named
    assert wa.classify_send_error("graph 503: [2] Service unavailable")[0] \
        == "transient"
    assert wa.classify_send_error("[130429] retry after 90") == ("flood", 90.0)
    # the window closed, or the type is wrong: not a number that went away
    assert wa.classify_send_error("graph 400: [131047] Re-engagement "
                                  "message")[0] != "dead"
    assert wa.classify_send_error("graph 400: [131051] Unsupported message "
                                  "type")[0] != "dead"
    assert wa.classify_send_error("boom") == ("unknown", 0.0)
