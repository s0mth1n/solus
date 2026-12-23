"""A chat turn parked on an approval card must outlive the turn timeout:
the card's own 10-minute clock governs, and stale cards never replay."""
import asyncio
from test_core import make_app, run


def _parked_turn(app, marker):
    async def stub(text, photo_id, reply_to, _queue=True):
        granted = await app._ask_request("create the daily stretch schedule")
        app.tg.sent.append(("text", marker.format(granted)))
    return stub


def test_parked_turn_survives_front_timeout(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.front_timeout = 1
    app._front_turn_inner = _parked_turn(app, "granted={}")

    async def go():
        turn = asyncio.ensure_future(
            app._front_turn_body("remind me to stretch daily", None, 7))
        for _ in range(200):                       # wait for the card
            if any("Okay to run this" in b or "schedule" in b
                   for k, b in app.tg.sent if k == "text"):
                break
            await asyncio.sleep(0.05)
        rid = app._REQ_BASE + app._req_seq
        assert rid in app.pending_approvals
        await asyncio.sleep(1.5)                   # past the old turn cap
        assert rid in app.pending_approvals        # card still answerable
        await app.handle({"callback_id": "cb1", "data": f"ap:{rid}",
                          "message_id": 99})
        await asyncio.wait_for(turn, timeout=10)
    run(go())
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert any("granted=True" in t for t in texts)
    assert not any("way too long" in t for t in texts)
    assert app._approval_awaiters == set()
    srv.stop()


def test_unparked_turn_still_times_out(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.front_timeout = 1

    async def stub(text, photo_id, reply_to, _queue=True):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            app.tg.sent.append(("text", "stub-cancelled"))
            raise
    app._front_turn_inner = stub

    async def go():
        await app._front_turn_body("think about this for a while", None, 7)
    run(asyncio.wait_for(go(), timeout=15))
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert any("way too long" in t for t in texts)
    assert any("stub-cancelled" in t for t in texts)
    srv.stop()


def test_card_timeout_closes_without_turn_kill(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.front_timeout = 2

    async def stub(text, photo_id, reply_to, _queue=True):
        import stick.agent as ag
        orig = ag.asyncio.wait_for
        # shrink the card's 600s clock for the test
        ag.asyncio.wait_for = lambda aw, timeout: orig(aw, timeout=0.3)
        try:
            granted = await app._ask_request("create the schedule")
        finally:
            ag.asyncio.wait_for = orig
        app.tg.sent.append(("text", f"granted={granted}"))
    app._front_turn_inner = stub

    async def go():
        await app._front_turn_body("remind me daily", None, 7)
    run(asyncio.wait_for(go(), timeout=15))
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert any("granted=False" in t for t in texts)
    assert not any("way too long" in t for t in texts)
    assert app.pending_approvals == {}
    srv.stop()


def test_parked_card_frees_the_lane_for_a_followup(tmp_path):
    """M6 (dogfood 12-09): a reminder parked on its approval card held the
    lane for the card's full 600s - every follow-up queued behind it and
    the card timed out "denied". The park must hand the lane back."""
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("set_reminder", {
            "when": "tomorrow 6pm",
            "text": "check back about the visa docs"})]},
        {"content": "the card is up"},
        {"content": "a follow-up answer"},
    ]})
    app.cfg.front_timeout = 30

    async def go():
        t1 = asyncio.ensure_future(app._safe_handle({
            "text": "if i don't send you the visa docs tonight, check "
                    "back with me tomorrow evening",
            "message_id": 1}))
        for _ in range(200):                       # wait for the card
            if any("Okay to run this" in b for k, b in app.tg.sent
                   if k == "text"):
                break
            await asyncio.sleep(0.05)
        assert app.pending_approvals, "the reminder never reached a card"
        # the follow-up must be answered while the card waits, never
        # queued behind it
        t2 = asyncio.ensure_future(app._safe_handle({
            "text": "what do you think about the backup plan?",
            "message_id": 2}))
        await asyncio.wait_for(t2, timeout=15)
        rid = app._REQ_BASE + app._req_seq
        await app.handle({"callback_id": "cb1", "data": f"ap:{rid}",
                          "message_id": 99})
        await asyncio.wait_for(t1, timeout=15)
    run(go())
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert any("follow-up answer" in t or "card is up" in t for t in texts)
    # the parked turn says it waits instead of going silent on the card
    assert any("Waiting for your OK" in t for t in texts)
    assert not any("Queued:" in t for t in texts)
    assert not any("way too long" in t for t in texts)
    assert app.pending_approvals == {}
    srv.stop()


def test_parked_card_serves_two_followups(tmp_path):
    """Harder M6 repro: TWO follow-ups during one parked card must both
    complete promptly - the second queues only behind the first's fast
    turn (with a notice naming both sides), never behind the card. The
    mock's lane-routed scripts make exact reply contents an artifact, so
    this pins the lane invariant, not the wording."""
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("set_reminder", {
            "when": "tomorrow 6pm",
            "text": "check back about the visa docs"})]},
        {"content": "the card is up"},
        {"content": "answer one"},
        {"content": "answer two"},
    ]})
    app.cfg.front_timeout = 30

    async def go():
        t1 = asyncio.ensure_future(app._safe_handle({
            "text": "if i don't send you the visa docs tonight, check "
                    "back with me tomorrow evening",
            "message_id": 1}))
        for _ in range(200):
            if any("Okay to run this" in b for k, b in app.tg.sent
                   if k == "text"):
                break
            await asyncio.sleep(0.05)
        assert app.pending_approvals
        t2 = asyncio.ensure_future(app._safe_handle({
            "text": "what do you think about the backup plan?",
            "message_id": 2}))
        t3 = asyncio.ensure_future(app._safe_handle({
            "text": "and what about the contingency budget?",
            "message_id": 3}))
        # both finish while the card is still waiting: the lane is free
        await asyncio.wait_for(asyncio.gather(t2, t3), timeout=15)
        rid = app._REQ_BASE + app._req_seq
        await app.handle({"callback_id": "cb1", "data": f"ap:{rid}",
                          "message_id": 99})
        await asyncio.wait_for(t1, timeout=15)
    run(go())
    texts = [b for k, b in app.tg.sent if k == "text"]
    # at most one transient queue notice (the second follow-up behind the
    # first), and it must name both sides
    queued = [t for t in texts if t.startswith("Queued:")]
    assert len(queued) <= 1
    for q in queued:
        assert "Running:" in q
    assert not any("way too long" in t for t in texts)
    assert app.pending_approvals == {}
    srv.stop()


def test_parked_card_time_never_leaks_into_an_unrelated_reminder(tmp_path):
    """Live m6 12-09 @440143c: while the visa card waited, 'remind me to
    buy milk' (no time) borrowed the card's 'tomorrow evening' as 1440
    minutes. A front reminder whose message names no time gets the
    60-minute default, never a model invention."""
    app, srv = make_app(tmp_path, {"front": [
        {"tool_calls": [("set_reminder", {
            "when": "tomorrow 6pm",
            "text": "check back about the visa docs"})]},
        # the card-steer check ("does this message amend the card?") is a
        # tool-less light call but pops a front step in the mock
        {"content": "NO"},
        {"tool_calls": [("set_reminder", {"minutes": 1440,
                                          "text": "Buy milk"})]},
        {"content": "milk reply"},
        {"content": "visa reply"},
    ]})
    app.cfg.front_timeout = 30

    async def go():
        t1 = asyncio.ensure_future(app._safe_handle({
            "text": "if i don't send you the visa docs tonight, check "
                    "back with me tomorrow evening",
            "message_id": 1}))
        for _ in range(200):
            if any("Okay to run this" in b for k, b in app.tg.sent
                   if k == "text"):
                break
            await asyncio.sleep(0.05)
        assert app.pending_approvals
        # the unrelated no-time reminder, while the card waits
        await asyncio.wait_for(app._safe_handle({
            "text": "remind me to buy milk", "message_id": 2}),
            timeout=15)
        rid = app._REQ_BASE + app._req_seq
        await app.handle({"callback_id": "cb1", "data": f"ap:{rid}",
                          "message_id": 99})
        await asyncio.wait_for(t1, timeout=15)
    run(go())
    texts = [b for k, b in app.tg.sent if k == "text"]
    # NO TIME, NO ROW (owner ruling 12-17, agent.py's reminder_no_time_asked):
    # the old default of an hour out was a promise he never made, so the ask
    # is answered by asking - and the card's parked time still may not leak
    # into it. What this test guards is unchanged; what the product says is
    # not the 60-minute default any more.
    assert any("I have not set anything yet" in t for t in texts), texts
    assert not any("in 60 minutes" in t for t in texts), texts
    assert not any("1440" in t for t in texts), texts
    milk = [r for r in app.store.reminders_upcoming(10)
            if "milk" in r["text"].lower()]
    assert milk == [], milk
    srv.stop()


def test_text_form_tool_call_never_reaches_the_owner(tmp_path):
    """Live m6 12-09 @7d3018d: with the visa card parked, 'remind me to
    buy milk' got the reply 'set_reminder(text="Buy milk", ...)' - the
    light model wrote the call as text and it shipped. A text-form call
    is salvaged into a real call; the owner never sees the raw text."""
    # KEYED (12-17): the steps say WHICH TURN they answer, because this turn
    # shape is legitimate and out of order - message 1 parks on the card,
    # message 2 runs to completion, and only then does message 1 resume. As
    # one list the steps were handed out in the order the calls happened, so
    # message 2's answer took the step written for message 1's resume and
    # message 1 took the last one. The None key is the card-steer check: a
    # tool-less light call that belongs to no turn.
    app, srv = make_app(tmp_path, {"front": {
        1: [{"tool_calls": [("set_reminder", {
                "when": "tomorrow 6pm",
                "text": "check back about the visa docs"})]},
            {"content": "visa reply"}],
        # the light model writes the call as text instead of calling it
        2: [{"content": 'set_reminder(text="Buy milk", when="in 30 minutes")'},
            {"content": "milk reply"}],
        None: [{"content": "NO"}],
    }})
    app.cfg.front_timeout = 30

    async def go():
        t1 = asyncio.ensure_future(app._safe_handle({
            "text": "if i don't send you the visa docs tonight, check "
                    "back with me tomorrow evening",
            "message_id": 1}))
        for _ in range(200):
            if any("Okay to run this" in b for k, b in app.tg.sent
                   if k == "text"):
                break
            await asyncio.sleep(0.05)
        assert app.pending_approvals
        await asyncio.wait_for(app._safe_handle({
            "text": "remind me to buy milk", "message_id": 2}),
            timeout=15)
        rid = app._REQ_BASE + app._req_seq
        await app.handle({"callback_id": "cb1", "data": f"ap:{rid}",
                          "message_id": 99})
        await asyncio.wait_for(t1, timeout=15)
    run(go())
    texts = [b for k, b in app.tg.sent if k == "text"]
    # the raw call never ships; a time he did not give is asked for, not
    # invented (owner ruling 12-17, agent.py's reminder_no_time_asked)
    assert not any("set_reminder(" in t for t in texts), texts
    assert any("I have not set anything yet" in t for t in texts), texts
    assert not any("in 60 minutes" in t for t in texts), texts
    milk = [r for r in app.store.reminders_upcoming(10)
            if "milk" in r["text"].lower()]
    assert milk == [], milk
    srv.stop()
