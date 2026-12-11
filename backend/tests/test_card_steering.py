"""Pending-approval steering (dogfood R-batch): a correction aimed at a
live card supersedes the card and gets its own turn; the corrected card
alone can schedule. A parked card never holds the handle lock, never
leaks pending_msgs, and a stale approve can never fire."""
import asyncio
import json
import time

from test_core import make_app, run


def _cards(app):
    return [b for k, b in app.tg.sent if k == "text"
            and "Okay to run this" in b]


def test_correction_to_pending_card_amends_it(tmp_path):
    """The full repro: remind 21:00 -> card -> 'actually make it 22:00'
    -> superseded card + corrected card -> approve -> ONE schedule at
    22:00, zero stale pending_msgs, correction answered."""
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("schedule_task", {"when": "tomorrow 9pm",
                                           "text": "call suresh"})]},
        {"content": "YES"},                  # card-steer judge
        {"tool_calls": [("schedule_task", {"when": "tomorrow 10pm",
                                           "text": "call suresh"})]},
        {"content": "NOTHING"},              # old turn unwinds quietly
        {"content": "moved it to 10pm"},
        {"content": "NOTHING"}] * 2,
        "worker": [{"content": "done"}]})

    async def go():
        # handle() awaits the turn, and the turn parks on the card:
        # production wraps it in a task (_route), the test does the same
        asyncio.ensure_future(app.handle(
            {"text": "call suresh tomorrow at 9pm",
             "message_id": 1}))
        for _ in range(200):
            if _cards(app):
                break
            await asyncio.sleep(0.05)
        assert len(_cards(app)) == 1
        assert "9pm" in _cards(app)[0]
        # the card posted: the originating message left pending_msgs
        assert app._pending("get") == {}
        rid1 = app._REQ_BASE + app._req_seq
        assert rid1 in app.pending_approvals
        # the correction runs WHILE the card is pending
        asyncio.ensure_future(app.handle({"text": "actually make it 10pm",
                                          "message_id": 2}))
        for _ in range(400):
            if len(_cards(app)) >= 2:
                break
            await asyncio.sleep(0.05)
        assert len(_cards(app)) == 2, [b for k, b in app.tg.sent]
        assert "10pm" in _cards(app)[1]
        # the stale card is closed: it can never schedule 9pm
        assert rid1 not in app.pending_approvals
        rid2 = app._REQ_BASE + app._req_seq
        assert rid2 != rid1 and rid2 in app.pending_approvals
        await app.handle({"callback_id": "cb1", "data": f"ap:{rid2}",
                          "message_id": 99})
        # POLL FOR THE ROW, DO NOT SLEEP A FIXED TIME (12-11). The approval
        # resumes a parked turn, which finishes its own model call before it
        # writes the schedule - measured ~4s on a loaded box against a
        # 2-second sleep here. The old fixed wait would have failed on a
        # fast machine against CORRECT code, which is a test that cannot
        # wait, not a product defect.
        for _ in range(200):
            _rows = app.store.db.execute(
                "SELECT id FROM schedules WHERE active = 1").fetchall()
            if _rows:
                break
            await asyncio.sleep(0.05)
    run(asyncio.wait_for(go(), timeout=30))
    rows = app.store.db.execute(
        "SELECT id, text, next_due, active FROM schedules").fetchall()
    live = [r for r in rows if r["active"] == 1]
    assert len(live) == 1, [dict(r) for r in rows]
    local = time.strftime("%H:%M", time.localtime(live[0]["next_due"]))
    assert local == "22:00", local
    # the correction was answered, not dropped
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert any("moved it to 10pm" in t for t in texts)
    # no stale pending messages survive
    assert app._pending("get") == {}
    # the correction is one user row, not two
    rows = app.store.db.execute(
        "SELECT content FROM messages WHERE role='user'").fetchall()
    assert sum(1 for r in rows if "actually make it 10pm"
               in (r["content"] or "")) <= 1
    srv.stop()


def test_unrelated_message_leaves_the_card_alone(tmp_path):
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("schedule_task", {"when": "tomorrow 9pm",
                                           "text": "call suresh"})]},
        {"content": "NO"},                   # judge: not a correction
        {"content": "it is 3pm"},            # the question's own turn
        {"content": "NOTHING"}] * 3,
        "worker": [{"content": "done"}]})

    async def go():
        asyncio.ensure_future(app.handle(
            {"text": "call suresh tomorrow at 9pm",
             "message_id": 1}))
        for _ in range(200):
            if _cards(app):
                break
            await asyncio.sleep(0.05)
        rid1 = app._REQ_BASE + app._req_seq
        asyncio.ensure_future(app.handle({"text": "what time is it now?",
                                          "message_id": 2}))
        await asyncio.sleep(3)
        assert rid1 in app.pending_approvals      # card survives
        # answer the card: the schedule lands
        await app.handle({"callback_id": "cb1", "data": f"ap:{rid1}",
                          "message_id": 99})
        await asyncio.sleep(2)
    run(asyncio.wait_for(go(), timeout=30))
    live = app.store.db.execute(
        "SELECT next_due FROM schedules WHERE active=1").fetchall()
    assert len(live) == 1
    assert time.strftime("%H:%M", time.localtime(
        live[0]["next_due"])) == "21:00"
    srv.stop()


def test_approved_tool_failure_is_spoken(tmp_path):
    """A schedule that fails AFTER its card was approved must be spoken:
    the reply says it failed even when the model claims success."""
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("schedule_task", {"when": "when pigs fly",
                                           "text": "check the challan"})]},
        {"content": "all set!"}],
        "worker": [{"content": "done"}]})

    async def go():
        asyncio.ensure_future(app.handle(
            {"text": "check the challan tomorrow when pigs fly",
             "message_id": 1}))
        for _ in range(200):
            if _cards(app):
                break
            await asyncio.sleep(0.05)
        assert len(_cards(app)) == 1
        rid = app._REQ_BASE + app._req_seq
        await app.handle({"callback_id": "cb1", "data": f"ap:{rid}",
                          "message_id": 99})
        await asyncio.sleep(3)
    run(asyncio.wait_for(go(), timeout=30))
    texts = [b for k, b in app.tg.sent if k == "text"
             and "Okay to run" not in b]
    assert any("did not go through" in t for t in texts), texts
    srv.stop()


def test_failed_turn_closes_the_loop(tmp_path):
    """A turn that dies mid-flight must not leave an unanswered user row:
    the next turn would re-act on it (the ghost-correction bug)."""
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}],
                                   "worker": [{"content": "done"}]})

    async def go():
        async def boom(item):
            app.store.add_message("chat", "user", "make it 22:00")
            raise RuntimeError("model exploded")
        orig = app._turn
        app._turn = boom
        await app.handle({"text": "make it 22:00", "message_id": 7})
        app._turn = orig
    run(asyncio.wait_for(go(), timeout=15))
    last = app.store.db.execute(
        "SELECT role, content FROM messages WHERE session='chat' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    assert last["role"] == "assistant"
    assert "Something broke" in last["content"]
    srv.stop()


def test_lock_held_past_cap_drops_queued_turn_with_a_note(tmp_path):
    """The model serializer is hung (a drip-fed provider stream held it):
    a new turn must not queue in silence forever (dogfood 12-08: turn_start,
    one chain_hold, then 15 min of nothing). Past one whole turn cap it
    drops with a note, and the note is saved so no open user row gets
    re-acted on by the next turn."""
    app, srv = make_app(tmp_path, {"front": [{"content": "hi"}],
                                   "worker": []})
    app.cfg.front_timeout = 1
    app.store.kv_set("turn_retried:9", "1")     # pin the give-up branch

    async def go():
        await app.front_lock.acquire()
        try:
            await app.handle({"text": "summarize the plan for tomorrow",
                              "message_id": 9})
        finally:
            app.front_lock.release()
    run(asyncio.wait_for(go(), timeout=20))
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert any("took way too long" in t for t in texts), texts
    last = app.store.db.execute(
        "SELECT role, content FROM messages WHERE session='chat' "
        "ORDER BY id DESC LIMIT 1").fetchone()
    assert last["role"] == "assistant"
    assert "took way too long" in last["content"]
    srv.stop()


def test_stall_notice_fires_even_after_a_dripped_delta(tmp_path):
    """A drip-feeding provider resets the read timeout on every chunk, so
    the stall note must not be suppressed by a seen delta (dogfood 12-08:
    15 min of drips, no note). The hard deadline still governs after."""
    app, srv = make_app(tmp_path, {"front": [{"content": "late"}],
                                   "worker": [{"content": "done"}]})
    app.cfg.front_stall_notice = 0.2
    app.cfg.front_timeout = 1.0
    app.store.kv_set("turn_retried:8", "1")     # pin the give-up branch

    async def go():
        async def drip(*a, **k):
            app._seen_this_turn = True     # a chunk landed, then nothing
            await asyncio.sleep(5)
        app._front_turn_inner = drip
        await app.handle({"text": "ping", "message_id": 8})
    run(asyncio.wait_for(go(), timeout=20))
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert any("Still on it" in t for t in texts), texts
    assert any("took way too long" in t for t in texts), texts
    srv.stop()


def test_stalled_turn_says_it_is_alive(tmp_path):
    """Provider weather reads as a dead phone: a turn with no visible
    output past front_stall_notice says so once; the hard deadline still
    governs after."""
    app, srv = make_app(tmp_path, {"front": [{"content": "late"}],
                                   "worker": [{"content": "done"}]})
    app.cfg.front_stall_notice = 0.2
    app.cfg.front_timeout = 1.0
    app.store.kv_set("turn_retried:5", "1")     # pin the give-up branch

    async def go():
        async def slow(*a, **k):
            await asyncio.sleep(5)
        app._front_turn_inner = slow
        await app.handle({"text": "ping", "message_id": 5})
    run(asyncio.wait_for(go(), timeout=20))
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert any("Still on it" in t for t in texts), texts
    assert any("took way too long" in t for t in texts), texts
    assert sum(1 for t in texts if "Still on it" in t) == 1
    srv.stop()
