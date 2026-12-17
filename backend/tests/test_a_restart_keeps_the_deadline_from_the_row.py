"""The wait after a failure is a fact about the row, not about memory.

A flood refusal tells us how long to wait. That wait used to live only in the
in-memory queue item's next_at (and as a prefix inside the error string), so a
restart that lost the queue lost the reason the row was waiting: a flood row
could go back out inside the penalty that caused it.

Now the kind, the wait and the time of the last attempt are columns, and one
function computes the moment from them. The failure path and the restart path
both call it, so they cannot disagree.
"""
import time

from test_core import make_app
from solus import telegram as T


def _store(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    return app, srv


def _row(app, **kw):
    did = app.store.delivery_add("telegram", "text", "the words")
    app.store.delivery_attempt(did, "flood_control:600", None,
                               kind=kw.get("kind", "flood"),
                               wait=kw.get("wait", 600.0),
                               now=kw.get("now", time.time()))
    row = app.store.db.execute("SELECT * FROM delivery WHERE id=?",
                               (did,)).fetchone()
    return did, dict(row)


def test_the_kind_and_the_wait_are_stored_as_values(tmp_path):
    app, srv = _store(tmp_path)
    try:
        did, row = _row(app)
        assert row["error_kind"] == "flood", row
        assert float(row["wait_s"]) == 600.0, row
        assert row["last_try"], row
    finally:
        srv.stop()


def test_the_deadline_is_computed_from_the_row(tmp_path):
    app, srv = _store(tmp_path)
    try:
        now = 1_000_000.0
        did, row = _row(app, wait=600.0, now=now)
        due = T.retry_deadline(row)
        # the platform's own wait, capped, plus the slack that lands after it
        assert due == now + min(600.0, T.FLOOD_CAP) + T.FLOOD_SLACK, due
        # a dead target is never due
        _, dead = _row(app, kind="dead", wait=0.0, now=now)
        assert T.retry_deadline(dead) is None
        # a reconnect waits for the adapter, not a timer
        _, rec = _row(app, kind="reconnect", wait=0.0, now=now)
        assert T.retry_deadline(rec) == now
    finally:
        srv.stop()


def _tg(app):
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    sent = []

    async def post(method, **kw):
        sent.append(kw.get("json") or kw.get("data") or {})
        return {"message_id": len(sent)}
    tg._post = post
    tg._sent_by_test = sent
    return tg


def _flood_failure(app, tmp_path):
    """A real failed send with a flood refusal, through the product path."""
    import asyncio
    tg = _tg(app)

    async def flood(method, **kw):
        raise RuntimeError("Too Many Requests: retry after 600")
    tg._post = flood
    asyncio.get_event_loop_policy()
    from test_core import run
    run(tg.send("the words"))
    row = app.store.db.execute(
        "SELECT * FROM delivery ORDER BY id DESC LIMIT 1").fetchone()
    return tg, dict(row)


def test_a_real_flood_failure_writes_the_kind_and_the_wait(tmp_path):
    """The product path, not a row built by the test."""
    app, srv = _store(tmp_path)
    try:
        _tg_, row = _flood_failure(app, tmp_path)
        assert row["error_kind"] == "flood", row
        assert float(row["wait_s"] or 0) == 600.0, row
        assert row["last_try"], row
    finally:
        srv.stop()


def test_a_restart_does_not_send_a_flood_row_early(tmp_path):
    """The queue item lost its deadline; the row still knows the wait."""
    app, srv = _store(tmp_path)
    try:
        from test_core import run
        _tg_, row = _flood_failure(app, tmp_path)
        tg = _tg(app)                      # a new process, same store
        tg._outbox = [{"kind": "text", "text": "the words", "id": row["id"],
                       "attempts": 1}]     # no next_at: the JSON lost it
        run(tg._flush_outbox())
        assert tg._sent_by_test == [], tg._sent_by_test
        assert tg._outbox and tg._outbox[0]["next_at"] > time.time() + 500, \
            tg._outbox
    finally:
        srv.stop()


def test_a_dead_row_gets_no_deadline_from_the_ledger(tmp_path):
    app, srv = _store(tmp_path)
    try:
        did, _r = _row(app, kind="dead", wait=0.0, now=time.time())
        tg = _tg(app)
        tg._outbox = [{"kind": "text", "text": "x", "id": did, "attempts": 1}]
        tg._deadlines_from_ledger()
        assert not tg._outbox[0].get("next_at"), tg._outbox[0]
    finally:
        srv.stop()
