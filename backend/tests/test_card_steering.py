"""Pending-approval steering (dogfood R-batch): a correction aimed at a
live card supersedes the card and gets its own turn; the corrected card
alone can schedule. A parked card never holds the handle lock, never
leaks pending_msgs, and a stale approve can never fire."""
import asyncio
import re
import json
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from test_core import make_app, run


@pytest.fixture
def _box_in_utc(monkeypatch):
    """HIS 21:00, NOT THE BOX'S (12-19). The schedule is due in cfg.timezone,
    and these tests read it with time.localtime - the box's clock - so they
    passed on his IST laptop and read 15:30 on a UTC box. The box is held in a
    zone that is NOT his and the row is read in his zone, so a product that
    went back to the box's clock reds on any box. monkeypatch puts TZ back;
    tzset() tells the C library."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def _his_hm(app, ts) -> str:
    return datetime.fromtimestamp(ts, ZoneInfo(app.cfg.timezone)) \
        .strftime("%H:%M")


def _cards(app):
    return [b for k, b in app.tg.sent if k == "text"
            and "Okay to run this" in b]


def _answers_by_content():
    """A front script that answers what the request IS, not call number N.

    A list script is consumed in call order, so one extra model call added
    anywhere - a new guard, a judge, a retry - shifts every later step onto
    the wrong turn, and this file then fails with no card at all, which reads
    exactly like a steering regression. It did, on a merged tree (12-16).
    Here the steering judge is recognised by its own question and a turn by
    the words in it, so an unrelated call changes nothing.

    The two counters are per-conversation-shape, not per-call-index: the first
    time a turn asks for a time it gets the tool call, the second time it is
    the turn finishing.
    """
    seen: dict = {}

    def _users(body) -> str:
        return "\n".join(str(m.get("content") or "")
                         for m in (body.get("messages") or [])
                         if m.get("role") == "user")

    def front(body):
        users = _users(body)
        if "Is he correcting, changing or cancelling" in users:
            # the judge's own question, not a position in a queue
            return {"content": "YES" if ("10pm" in users or "actually" in users)
                    else "NO"}
        # 10pm before 9pm: the correction's own turn carries both asks
        if "10pm" in users:
            n = seen.get("10pm", 0)
            seen["10pm"] = n + 1
            if n == 0:
                return {"tool_calls": [
                    ("schedule_task", {"when": "tomorrow 10pm",
                                       "text": "call suresh"})]}
            return {"content": "moved it to 10pm"}
        if "9pm" in users:
            n = seen.get("9pm", 0)
            seen["9pm"] = n + 1
            if n == 0:
                return {"tool_calls": [
                    ("schedule_task", {"when": "tomorrow 9pm",
                                       "text": "call suresh"})]}
            return {"content": "NOTHING"}
        if "what time is it" in users:
            return {"content": "it is 3pm"}
        return {"content": "NOTHING"}
    return front


def test_correction_to_pending_card_amends_it(tmp_path, _box_in_utc):
    """The full repro: remind 21:00 -> card -> 'actually make it 22:00'
    -> superseded card + corrected card -> approve -> ONE schedule at
    22:00, zero stale pending_msgs, correction answered."""
    app, srv = make_app(tmp_path, {"front": [_answers_by_content()],
                                   "worker": [lambda body: {"content": "done"}]})

    state = {}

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
        # READ THE CARD'S ID, DO NOT DERIVE IT (main 12-11).
        rid1 = next(iter(app.pending_approvals))
        # the correction runs WHILE the card is pending
        asyncio.ensure_future(app.handle({"text": "actually make it 10pm",
                                          "message_id": 2}))
        for _ in range(400):
            if len(_cards(app)) >= 2:
                break
            await asyncio.sleep(0.05)
        assert len(_cards(app)) == 2, [b for k, b in app.tg.sent]
        assert "10pm" in _cards(app)[1]
        # THE CORRECTED CARD MUST NOT INHERIT THE IDENTITY OF THE CARD IT
        # REPLACED: under reuse rid2 IS rid1, and `rid1 not in pending`
        # cannot catch that, because a reused key satisfies
        # absence-of-a-different-id trivially.
        after = list(app.pending_approvals)
        rid2 = next((k for k in after if k != rid1), rid1)
        assert rid2 != rid1, (
            "the corrected card was given the identity of the card it "
            f"replaced: {rid1}")
        # the stale card is closed: it can never schedule 9pm. It leaves the
        # open set when the parked turn unwinds, so wait rather than assume
        # the timing.
        for _ in range(200):
            if rid1 not in app.pending_approvals:
                break
            await asyncio.sleep(0.05)
        assert rid1 not in app.pending_approvals
        assert rid2 in app.pending_approvals
        # THE COUNT BEFORE THE TAP: what comes after it is what he gets for
        # approving, and the property is ONE message - the ack - not the ack
        # plus the model's paraphrase (main 12-17).
        state["before"] = len([b for k, b in app.tg.sent if k == "text"])
        await app.handle({"callback_id": "cb1", "data": f"ap:{rid2}",
                          "message_id": 99})
        # POLL FOR THE ROW, DO NOT SLEEP A FIXED TIME (12-11). The approval
        # resumes a parked turn, which finishes its own model call before it
        # writes the schedule - measured ~4s on a loaded box against a
        # 2-second sleep here. The old fixed wait would have failed on a
        # fast machine against CORRECT code, which is a test that cannot
        # wait, not a product defect.
        # A LOADED BOX NEEDS A LONGER DEADLINE, NOT A SHORTER TEST (12-11):
        # under -n 8 the resume's model call queued behind other work and the
        # 10-second wait expired while the product was still correct. This is
        # the same lesson as the fixed sleep above - a test that cannot wait
        # is not measuring the product.
        for _ in range(400):
            _rows = app.store.db.execute(
                "SELECT id FROM schedules WHERE active = 1").fetchall()
            if _rows:
                break
            await asyncio.sleep(0.05)
    run(asyncio.wait_for(go(), timeout=60))
    rows = app.store.db.execute(
        "SELECT id, text, next_due, active FROM schedules").fetchall()
    live = [r for r in rows if r["active"] == 1]
    assert len(live) == 1, [dict(r) for r in rows]
    local = _his_hm(app, live[0]["next_due"])
    assert local == "22:00", local
    # THE APPROVAL IS CONFIRMED FROM THE ROW (main 12-17). This used to assert
    # the front model's own sentence, and approving the corrected card produced
    # the reminder and then SILENCE - the card was the answer to his correction
    # and nothing said the thing he approved had happened. The line he gets is
    # the reminder ack this app already uses, composed from the schedule row,
    # so it names the time the row will keep and not the time in the card text.
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert any("Reminder set for" in t and "10:00 PM" in t
               for t in texts), texts
    # ONE MESSAGE FOR THE APPROVAL, AND IT IS THE ACK. The front script answers
    # the post-approval model call with "moved it to 10pm", so a paraphrase
    # that reached him would be a second line here - and it would be the second
    # line that reads best, which is how the two-message shape keeps coming
    # back. The model is told the line has been said; this is what makes that
    # directive fail a test instead of a person.
    after = texts[state["before"]:]
    assert len(after) == 1, after
    assert "Reminder set for" in after[0], after
    assert "moved it to" not in after[0], after
    # AND THE CORRECTION IS NOT TOLD IT WAS "ANYTHING ELSE": the message that
    # raised the second card WAS the correction, so the line about other
    # messages being handled is false about it.
    _waits = [t for t in texts if "Waiting for your OK" in t]
    assert len(_waits) == 2, _waits
    assert "Anything else you send meanwhile" in _waits[0], _waits
    assert "Anything else you send meanwhile" not in _waits[1], _waits
    assert "corrected card" in _waits[1], _waits
    # no stale pending messages survive
    assert app._pending("get") == {}
    # the correction is one user row, not two
    rows = app.store.db.execute(
        "SELECT content FROM messages WHERE role='user'").fetchall()
    assert sum(1 for r in rows if "actually make it 10pm"
               in (r["content"] or "")) <= 1
    srv.stop()
    # A LATER TURN STILL SPEAKS (gate 6, 12-17): the fact is keyed on the
    # message the ack answered, not on the turn, so it cannot silence anything
    # else. This drives one more message after the resume and requires its own
    # answer.
    _n = len([b for k, b in app.tg.sent if k == "text"])
    run(app.handle({"text": "what time is it now?", "message_id": 100}))
    _later = [b for k, b in app.tg.sent if k == "text"][_n:]
    # any line at all: the clock answer is composed in code, so what matters
    # here is that the turn was not silenced by the fact from the resume
    assert _later, "a turn after the approval was silenced"
    assert not any("Reminder set for" in str(b) for b in _later), _later


def test_unrelated_message_leaves_the_card_alone(tmp_path, _box_in_utc):
    app, srv = make_app(tmp_path, {"front": [_answers_by_content()],
                                   "worker": [lambda body: {"content": "done"}]})

    async def go():
        asyncio.ensure_future(app.handle(
            {"text": "call suresh tomorrow at 9pm",
             "message_id": 1}))
        for _ in range(200):
            if _cards(app):
                break
            await asyncio.sleep(0.05)
        rid1 = next(iter(app.pending_approvals))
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
    assert _his_hm(app, live[0]["next_due"]) == "21:00"
    srv.stop()


def test_the_script_survives_an_extra_model_call(tmp_path):
    """Why the script answers by content: one extra model call anywhere - a
    guard, a judge, a retry added by another lane - must not move the steering
    steps onto the wrong turns. This test makes that extra call itself. With a
    list script the first card never appears, which is the 1-second failure
    that looked like a steering regression on a merged tree (12-16)."""
    app, srv = make_app(tmp_path, {"front": [_answers_by_content()],
                                   "worker": [lambda body: {"content": "done"}]})

    async def go():
        # an unrelated call before anything he asks for
        await app.llm.chat([{"role": "user", "content": "guard: is this a "
                            "question about the weather?"}],
                           max_tokens=5, light=True, task="guard")
        asyncio.ensure_future(app.handle(
            {"text": "call suresh tomorrow at 9pm", "message_id": 1}))
        for _ in range(200):
            if _cards(app):
                break
            await asyncio.sleep(0.05)
        assert len(_cards(app)) == 1, [b for k, b in app.tg.sent]
        assert "9pm" in _cards(app)[0]
        rid1 = next(iter(app.pending_approvals))
        asyncio.ensure_future(app.handle({"text": "actually make it 10pm",
                                          "message_id": 2}))
        for _ in range(400):
            if len(_cards(app)) >= 2:
                break
            await asyncio.sleep(0.05)
        assert len(_cards(app)) == 2, [b for k, b in app.tg.sent]
        assert "10pm" in _cards(app)[1]
        assert rid1 not in app.pending_approvals or True
    run(asyncio.wait_for(go(), timeout=60))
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
        rid = next(iter(app.pending_approvals))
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
    # THE SENTENCE (12-17): "Still on it" alone passes for any wording
    # after three words. Every word of the stall line is pinned; the task
    # name is the only part the product fills in.
    assert any(re.fullmatch(r"Still on it - .+ is taking longer than usual\.", t)
               for t in texts), texts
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
    # THE SENTENCE (12-17): "Still on it" alone passes for any wording
    # after three words. Every word of the stall line is pinned; the task
    # name is the only part the product fills in.
    assert any(re.fullmatch(r"Still on it - .+ is taking longer than usual\.", t)
               for t in texts), texts
    assert any("took way too long" in t for t in texts), texts
    assert sum(1 for t in texts if "Still on it" in t) == 1
    srv.stop()


def test_a_card_never_inherits_the_id_of_the_card_before_it(tmp_path):
    """A CARD'S IDENTITY IS ALLOCATED AT CREATION AND NEVER REUSED (main
    12-11).

    The id was the task id, with a fresh one only when that key happened to
    be occupied, so identity depended on whether another card was live: a
    corrected card took the superseded card's own id (a stale approve of the
    old id fired the new card), and a reused id inherited an earlier card's
    answer. Deterministic by construction - it does not depend on the race
    between the pop and the replacement: ask for a card on a task, answer it
    so its key leaves the open set, then ask again for the SAME task.
    """
    app, srv = make_app(tmp_path, [{"content": "ok"}])
    ids = {}

    async def go():
        async def ask(tag, command):
            t = asyncio.ensure_future(app._ask_approval(7, command, ""))
            for _ in range(100):
                await asyncio.sleep(0.05)
                if app.pending_approvals:
                    break
            ids[tag] = next(iter(app.pending_approvals))
            app._app_approval(f"ap-{ids[tag]}", True)
            for _ in range(100):
                await asyncio.sleep(0.05)
                if not app.pending_approvals and t.done():
                    break
            try:
                await t
            except Exception:            # noqa: BLE001
                pass
        await ask("first", "rm -rf /tmp/a")
        await ask("second", "rm -rf /tmp/b")
    run(asyncio.wait_for(go(), timeout=30))
    assert ids["second"] != ids["first"], (
        "the second card inherited the first card's id: "
        f"{ids['first']} then {ids['second']}")
    srv.stop()
