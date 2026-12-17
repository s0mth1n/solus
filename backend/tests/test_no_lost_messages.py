"""Dogfood 12-09 (70a41eb): a second message sent while a turn is in
flight was silently dropped - a weather job 50s after the bitcoin job
vanished, thanks mid-job got no reply, "stop that" then said "Nothing
got started". Invariant: every inbound message is persisted and must
produce a task, a queued turn, or a reply."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402
from test_core import turns_called  # noqa: E402


def test_three_messages_during_a_slow_turn_all_handled(tmp_path):
    app, srv = make_app(tmp_path, {
        # ANSWERS KEYED BY THE MESSAGE THEY ANSWER (12-17). This fixture used
        # to be one front list of three steps: "explain done", the weather
        # delegate, and its ack. The first answer trips the claim-without-call
        # retry, so message 1's turn made a second call and took the delegate
        # step written for message 2 - the weather task started before he asked
        # for it, and he never got his answer. Keyed, message 1's turn owns the
        # retry's second answer and message 2's turn owns the delegate.
        "front": {
            1: [{"delay": 8, "content": "explain done"},
                {"content": "explain done"}],
            2: [{"tool_calls": [("delegate_task", {
                    "title": "pune weather",
                    "brief": "check the weather in pune and save it to "
                             "weather.txt"})]},
                {"content": "on it, weather task started"}],
        },
        "worker": [{"content": "sunny\nSTATUS: DONE"}],
        "quick": []})
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 14              # production stitching stays on
    app.cfg.quick_lane_after = 2

    async def go():
        await app.handle({"text": "explain the history of rivers in "
                                  "the indian subcontinent in detail?",
                          "message_id": 1})
        await asyncio.sleep(5)
        await app.handle({"text": "check the weather in pune and save "
                                  "it to weather.txt", "message_id": 2})
        await asyncio.sleep(5)
        await app.handle({"text": "thanks", "message_id": 3})
        for _ in range(600):
            rows = app.store.db.execute(
                "SELECT id FROM tasks").fetchall()
            texts = [b for k, b in app.tg.sent if k == "text"]
            thanks_done = any(mid == 3 for mid, _ in app.tg.reacts) \
                or any("welcome" in t.lower() or "any time" in t.lower()
                       for t in texts)
            if rows and any("explain done" in t for t in texts) \
                    and thanks_done:
                return
            await asyncio.sleep(0.1)
        raise AssertionError(
            f"tasks={app.store.db.execute('SELECT title, status FROM tasks').fetchall()}, "
            f"sent={app.tg.sent}")

    run(asyncio.wait_for(go(), timeout=90))
    texts = [b for k, b in app.tg.sent if k == "text"]
    # message 1: its turn answered
    assert any("explain done" in t for t in texts), texts
    # message 2: produced a task or a reply, never vanished
    tasks = app.store.db.execute(
        "SELECT title, brief, status FROM tasks").fetchall()
    assert any("weather" in (t["title"] + (t["brief"] or "")).lower()
               for t in tasks), [dict(t) for t in tasks]
    # message 3: thanks got a reply (reaction or text)
    assert any(mid == 3 for mid, _ in app.tg.reacts) \
        or any("welcome" in t.lower() or "any time" in t.lower()
               for t in texts), (app.tg.reacts, texts)
    # all three persisted in history
    hist = app.store.db.execute(
        "SELECT content FROM messages WHERE session='chat' AND "
        "role='user'").fetchall()
    bodies = " ".join(r["content"] for r in hist)
    assert "explain" in bodies and "weather" in bodies \
        and "thanks" in bodies, bodies
    # no internal burst label ever reaches the owner
    assert not any("handle each" in t for t in texts), texts
    # ONE CALL COUNT PER TURN, which is the property the shared list could not
    # express: message 1's turn is the slow answer plus the retry's second
    # answer, message 2's is the delegate and its ack. Before the answers were
    # keyed this was {1: 2, 2: 1} - message 2's step spent on message 1.
    assert turns_called(srv) == {1: 2, 2: 2}, turns_called(srv)
    # THE QUEUED NOTICE IS A TIMER NOW (12-15), not an immediate send: it
    # fires only if the message is still waiting 4s after it was queued.
    # Message 2 is queued at +5s behind a turn that ends at +9s, so its
    # turn starts 3s later - right at the timer's edge - and whether a
    # notice appears is a race this test must not hang on. The notice has
    # its own two tests: ..._fires_when_the_wait_outlasts_the_timer and
    # ..._is_absent_when_the_turn_starts_inside_the_timer. What this test
    # exists for is that the message is not lost, asserted above.
    srv.stop()


def test_queued_notice_fires_when_the_wait_outlasts_the_timer(tmp_path):
    """The other half of the 12-15 timer rule: a message that really does
    wait still gets its notice. Queued at +5s behind a turn that runs to
    +15s, the notice goes out 4s after queueing (+9s), naming the queued
    message and the running job. Before 12-15 it went out at +5s, the
    instant the lock was found held."""
    app, srv = make_app(tmp_path, {
        # keyed: the essay answer trips the claim retry, so its turn makes two
        # calls and message 2's turn keeps its own answer (12-17)
        "front": {1: [{"delay": 14, "content": "essay done"},
                     {"content": "essay done"}],
                  2: [{"content": "on it, weather task started"}]},
        "worker": [{"content": "sunny\nSTATUS: DONE"}],
        "quick": []})
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 0
    app.cfg.quick_lane_after = 2

    async def go():
        await app.handle({"text": "explain the history of rivers in "
                                  "the indian subcontinent in detail?",
                          "message_id": 1})
        await asyncio.sleep(5)
        await app.handle({"text": "check the weather in pune and save "
                                  "it to weather.txt", "message_id": 2})
        for _ in range(200):
            if any(t.startswith("Queued")
                   for t in [b for k, b in app.tg.sent if k == "text"]):
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f"no queued notice: {app.tg.sent}")

    run(asyncio.wait_for(go(), timeout=40))
    srv.stop()
    texts = [b for k, b in app.tg.sent if k == "text"]
    notice = next(t for t in texts if t.startswith("Queued"))
    assert notice.startswith(
        "Queued: check the weather in pune and save it to weather.txt"), notice
    assert "Running: explain the history of rivers" in notice, notice
    # no call count here on purpose: this test stops waiting the moment the
    # notice appears (+9s) while the essay turn runs to +14s, so what it can
    # see is a turn still in flight. The count belongs to the test that waits
    # for the answer (12-17)


def test_queued_notice_is_absent_when_the_turn_starts_inside_the_timer(
        tmp_path):
    """The timer's other edge (12-15): a message whose turn starts inside
    the 4s window gets no notice at all. Queued at +10s behind a turn
    that runs to +13s, its turn starts 2s after queueing and the pending
    notice is cancelled, so no "Queued:" line reaches the owner. Before
    12-15 the notice went out the instant the lock was found held."""
    app, srv = make_app(tmp_path, {
        "front": {1: [{"delay": 12, "content": "essay done"},
                     {"content": "essay done"}],
                  2: [{"content": "on it"}]},
        "worker": [{"content": "sunny\nSTATUS: DONE"}],
        "quick": []})
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 0
    app.cfg.quick_lane_after = 2

    async def go():
        await app.handle({"text": "explain the history of rivers in "
                                  "the indian subcontinent in detail?",
                          "message_id": 1})
        await asyncio.sleep(10)
        await app.handle({"text": "check the weather in pune and save "
                                  "it to weather.txt", "message_id": 2})
        # past the moment a notice would have fired (queue + 4s) and past
        # the end of the running turn, so an immediate notice is caught
        for _ in range(140):
            texts = [b for k, b in app.tg.sent if k == "text"]
            if any("essay done" in t for t in texts):
                break
            await asyncio.sleep(0.1)
        await asyncio.sleep(1)

    run(asyncio.wait_for(go(), timeout=40))
    srv.stop()
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert not any(t.startswith("Queued") for t in texts), texts
    assert turns_called(srv) == {1: 2, 2: 1}, turns_called(srv)
