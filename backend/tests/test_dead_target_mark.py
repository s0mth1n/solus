"""A dead target costs one attempt, not a retry budget.

Measured before this: a permanent failure ("403 chat not found") spent nine
HTTP calls to settle the row, and the next message to the same address spent
six more and landed as pending - because target_dead() was only ever read
inside _mark_dead, never at the send. The mark is only worth having if the
send path asks (12-16).
"""

import asyncio

from test_core import make_app
from stick import telegram as T


def _tg(tmp_path, monkeypatch, error, calls):
    app, srv = make_app(tmp_path, {})
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)

    async def post(method, **kw):
        calls.append(kw.get("json", {}).get("text"))
        raise RuntimeError(error)
    monkeypatch.setattr(tg, "_post", post)
    return tg, srv


def test_a_marked_target_costs_one_attempt_and_no_retry_budget(
        tmp_path, monkeypatch):
    calls = []
    tg, srv = _tg(tmp_path, monkeypatch, "403 chat not found", calls)
    try:
        asyncio.run(tg.send("first answer"))
        assert tg.target_dead(), "the mark was not recorded"
        calls.clear()
        asyncio.run(tg.send("second answer"))
        # ONE ATTEMPT, NOT A RETRY BUDGET. The send is still attempted, and
        # that is deliberate: it is what lets a target that comes back to
        # life clear its own mark on the next reply. What the mark buys is
        # that the retry budget is skipped (one call plus the plain-text
        # fallback, where it used to be six), not that the send stops.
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


# ---------- the mark is visible from the chat (row 12) ----------

def _marked_app(tmp_path, monkeypatch):
    """An app whose Telegram target is marked dead by a real 403.

    The real adapter is the subject here (the mark lives on it), so what it
    says is captured at _say rather than at a fake transport, and the backoff
    is shortened so the test measures the mark and not the clock.
    """
    calls, said = [], []
    monkeypatch.setattr(T, "OUTBOX_BACKOFF", 0.01, raising=False)
    monkeypatch.setattr(T, "OUTBOX_RETRY_MAX", 0.02, raising=False)
    app, srv = make_app(tmp_path, {})
    tg = T.Telegram(token="t", allowed_users=[1], store=app.store)

    async def post(method, **kw):
        calls.append(kw.get("json", {}).get("text"))
        raise RuntimeError("403 chat not found")
    monkeypatch.setattr(tg, "_post", post)
    app.tg = tg

    async def say(text, **kw):
        said.append(str(text))
        return 1
    app._say = say
    return app, srv, tg, said


def test_the_mark_is_in_the_mark_itself_not_only_a_boolean(tmp_path,
                                                           monkeypatch):
    app, srv, tg, said = _marked_app(tmp_path, monkeypatch)
    try:
        asyncio.run(tg.send("first answer"))
        info = tg.dead_target_info()
        assert info, "the mark carries nothing he could act on"
        assert "chat not found" in info["why"], info
        assert info["ts"] > 0
        assert tg.target_dead() is True
    finally:
        srv.stop()


def test_deliveries_says_the_address_is_marked_and_why(tmp_path, monkeypatch):
    """/deliveries is where he looks. A list of failed rows without the mark
    reads as a channel still trying."""
    app, srv, tg, said = _marked_app(tmp_path, monkeypatch)
    try:
        asyncio.run(tg.send("first answer"))
        asyncio.run(app._command("/deliveries", {"message_id": 1}))
        assert "marked dead" in said[-1], said[-1]
        assert "chat not found" in said[-1], said[-1]
        assert "clears itself" in said[-1], said[-1]
    finally:
        srv.stop()


def test_deliveries_with_no_mark_says_nothing_about_one(tmp_path,
                                                        monkeypatch):
    # the real adapter, because /deliveries reads both its ledger and its
    # mark; the fake transport used elsewhere in the suite has neither
    app, srv = make_app(tmp_path, {})
    app.tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    said = []

    async def say(text, **kw):
        said.append(str(text))
        return 1
    app._say = say
    try:
        asyncio.run(app._command("/deliveries", {"message_id": 1}))
        assert "marked dead" not in said[-1], said[-1]
    finally:
        srv.stop()


def test_a_success_takes_the_line_away(tmp_path, monkeypatch):
    app, srv, tg, said = _marked_app(tmp_path, monkeypatch)
    try:
        asyncio.run(tg.send("first answer"))
        assert tg.dead_target_info()

        async def ok(method, **kw):
            return {"message_id": 1}
        monkeypatch.setattr(tg, "_post", ok)
        asyncio.run(tg.send("second answer"))
        assert tg.dead_target_info() == {}
        asyncio.run(app._command("/deliveries", {"message_id": 2}))
        assert "marked dead" not in said[-1], said[-1]
    finally:
        srv.stop()


def test_a_dead_row_says_why_it_is_dead(tmp_path, monkeypatch):
    """A row marked dead says the address refused it, not just FAILED.

    "FAILED" on its own reads as a transient failure that is still being
    retried, which is the one thing a dead target is not.
    """
    app, srv, tg, said = _marked_app(tmp_path, monkeypatch)
    try:
        asyncio.run(tg.send("first answer"))
        asyncio.run(tg._flush_outbox(force=True))
        asyncio.run(app._command("/deliveries", {"message_id": 1}))
        text = said[-1]
        assert "FAILED" in text, text
        assert "dead target" in text or "chat not found" in text, text
    finally:
        srv.stop()


def test_the_first_death_is_the_one_recorded(tmp_path, monkeypatch):
    """Four sends to the same dead address leave ONE mark, with its first ts.

    The mark used to be rewritten on every failed attempt, so "marked dead
    since <when>" could only ever mean "as of the last attempt" - a counter
    with a timestamp on it rather than a mark.
    """
    app, srv, tg, said = _marked_app(tmp_path, monkeypatch)
    try:
        marks = []
        real = tg._note_dead_target

        def counting(why=""):
            marks.append(why)
            return real(why)
        monkeypatch.setattr(tg, "_note_dead_target", counting)
        asyncio.run(tg.send("one"))
        first = tg.dead_target_info()
        assert first, "the first send did not mark the target"
        for n in ("two", "three", "four"):
            asyncio.run(tg.send(n))
        assert len(marks) == 1, f"{len(marks)} marks for one dead address"
        after = tg.dead_target_info()
        assert after["ts"] == first["ts"], (first, after)
        assert "chat not found" in after["why"]
    finally:
        srv.stop()


def test_a_failed_send_writes_its_own_row_dead_now(tmp_path, monkeypatch):
    """The row and the head line must not disagree about the same message.

    A direct send that fails permanently left its row 'pending' with an empty
    error until a flush got round to it, so /deliveries showed "pending:
    <summary>" under a head line saying the chat was dead.
    """
    app, srv, tg, said = _marked_app(tmp_path, monkeypatch)
    try:
        asyncio.run(tg.send("first answer"))
        rows = tg.deliveries()
        assert rows, "no delivery row was written"
        assert rows[0]["state"] == "dead", rows[0]
        assert "dead target" in (rows[0]["error"] or ""), rows[0]
    finally:
        srv.stop()


def test_the_deliveries_list_shows_the_dead_row_under_the_head(tmp_path,
                                                              monkeypatch):
    """The message queued at the moment of death is in the LIST, not the log.

    He reads /deliveries, so the row that says a message died has to be in the
    same answer as the head line that says why - otherwise the head line
    explains a death whose message he cannot find.
    """
    app, srv, tg, said = _marked_app(tmp_path, monkeypatch)
    try:
        asyncio.run(tg.send("the answer he will never get"))
        asyncio.run(app._command("/deliveries", {"message_id": 1}))
        text = said[-1]
        assert "marked dead" in text, text
        assert "FAILED" in text, text
        assert "dead target" in text or "chat not found" in text, text
    finally:
        srv.stop()


# ---------- the record itself (stick/deadmark.py) ----------

def test_a_mark_with_no_address_is_never_written(tmp_path):
    """A mark with no address would silence every number.

    Both doors ask the record with whatever address they have, and an empty
    one happens (a WhatsApp channel built before its recipient is known). The
    record refuses it, and the failure mode if that regressed is silent: every
    send would be treated as dead. So it is a test, not a comment.
    """
    from stick import deadmark as dm
    from stick.store import Store
    store = Store(str(tmp_path))
    for who in ("", None):
        assert dm.mark(store, "k", who, "403 chat not found") is False
        assert dm.marked(store, "k", who) is False
        assert dm.info(store, "k", who) == {}
        dm.clear(store, "k", who)            # no crash, nothing written
    assert store.kv_get("k") in (None, "", "{}")


def test_the_record_writes_once_and_keeps_the_first_reason(tmp_path):
    from stick import deadmark as dm
    from stick.store import Store
    store = Store(str(tmp_path))
    assert dm.mark(store, "k", "+911234567890", "first reason") is True
    first = dm.info(store, "k", "+911234567890")
    assert first["why"] == "first reason"
    assert dm.mark(store, "k", "+911234567890", "later reason") is False
    assert dm.info(store, "k", "+911234567890")["why"] == "first reason"
    assert dm.info(store, "k", "+911234567890")["ts"] == first["ts"]
    # ANOTHER ADDRESS IS ANOTHER KEY, so it neither replaces this record nor
    # is replaced by it (see test_two_addresses_on_one_door_keep_their_own).
    assert dm.mark(store, "k", "+910000000000", "other") is True
    assert dm.info(store, "k", "+911234567890")["why"] == "first reason"
    assert dm.info(store, "k", "+910000000000")["why"] == "other"
    dm.clear(store, "k", "+911234567890")
    assert dm.marked(store, "k", "+911234567890") is False


def test_two_addresses_on_one_door_keep_their_own_mark(tmp_path):
    """Two Telegram chats on one store must not overwrite each other.

    Driven before the key carried the address: chat 1 and chat 2 both failing
    gave alternating writes, chat 1 ended up unmarked while chat 2 held the
    record, and whichever wrote last was the only one /deliveries could see -
    the "timestamp moves on every send" defect, one level out.
    """
    from stick import deadmark as dm
    from stick.store import Store
    store = Store(str(tmp_path))
    assert dm.mark(store, "tg_dead_target", "chat-1", "403 chat not found")
    first = dm.info(store, "tg_dead_target", "chat-1")
    assert dm.mark(store, "tg_dead_target", "chat-2", "403 chat not found")
    # marking the second did not touch the first
    assert dm.info(store, "tg_dead_target", "chat-1")["ts"] == first["ts"]
    # a stream of failures on the second does not move the first's ts either
    for _ in range(3):
        dm.mark(store, "tg_dead_target", "chat-2", "again")
    assert dm.info(store, "tg_dead_target", "chat-1")["ts"] == first["ts"]
    assert dm.info(store, "tg_dead_target", "chat-2")["why"] == "403 chat not found"
    # clearing one leaves the other
    dm.clear(store, "tg_dead_target", "chat-1")
    assert dm.marked(store, "tg_dead_target", "chat-1") is False
    assert dm.marked(store, "tg_dead_target", "chat-2") is True


def test_a_mark_written_before_the_key_carried_its_address_is_still_read(
        tmp_path):
    """An upgrade must not silently un-mark an address that is still dead."""
    import json
    from stick import deadmark as dm
    from stick.store import Store
    store = Store(str(tmp_path))
    store.kv_set("tg_dead_target", json.dumps(
        {"chat_id": "chat-1", "ts": 1700000000.0, "why": "old mark"}))
    rec = dm.info(store, "tg_dead_target", "chat-1")
    assert rec["why"] == "old mark"
    assert dm.info(store, "tg_dead_target", "chat-2") == {}
    # and clearing the address clears the old record too
    dm.clear(store, "tg_dead_target", "chat-1")
    assert dm.marked(store, "tg_dead_target", "chat-1") is False
