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


def test_three_messages_during_a_slow_turn_all_handled(tmp_path):
    app, srv = make_app(tmp_path, {
        "front": [
            {"delay": 8, "content": "explain done"},
            {"tool_calls": [("delegate_task", {
                "title": "pune weather",
                "brief": "check the weather in pune and save it to "
                         "weather.txt"})]},
            {"content": "on it, weather task started"}],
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
    # the queued message said so at once instead of sitting silent
    assert any(t.startswith("Queued") for t in texts), texts
    srv.stop()
