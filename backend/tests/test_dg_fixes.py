"""Dogfood 12-09 partial DG results on fe4303d: thanks swallowed behind a
running job, ambiguous stop denying work, keep-qualifier stops, status
answers that were the stall line, stale prices presented as current."""
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402


def _sent(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_thanks_during_long_turn_is_handled_at_once(tmp_path):
    """DG-1: 'thanks' during a running job got no reply - it waited
    behind the job's turn. It is command-class now: immediate."""
    app, srv = make_app(tmp_path, {
        "front": [{"delay": 6, "content": "job done"}],
        "worker": [], "quick": []})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0

    async def go():
        job = asyncio.ensure_future(app.handle(
            {"text": "write a long essay about rivers", "message_id": 1}))
        await asyncio.sleep(0.5)          # the job turn owns the lock
        t0 = time.time()
        await app.handle({"text": "thanks", "message_id": 2})
        dt = time.time() - t0
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)
        return dt
    dt = run(asyncio.wait_for(go(), timeout=30))
    assert dt < 4, f"thanks waited {dt:.1f}s behind the job turn"
    rows = app.store.db.execute(
        "SELECT content FROM messages WHERE session='chat' AND "
        "role='user' AND content='thanks'").fetchall()
    assert rows, "the thanks never landed in history"
    srv.stop()


def test_status_in_a_burst_stays_its_own_command(tmp_path):
    """DG-3: a status ask merged into the job's burst and the only reply
    was the stall line. A status message always splits out and answers
    with the task list immediately, mid-turn."""
    app, srv = make_app(tmp_path, {
        "front": [{"delay": 6, "content": "job done"}],
        "worker": [], "quick": []})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0

    async def go():
        job = asyncio.ensure_future(app.handle(
            {"text": "write a long essay about rivers", "message_id": 1}))
        await asyncio.sleep(0.5)
        t0 = time.time()
        await app.handle({"text": "what's the status", "message_id": 2})
        dt = time.time() - t0
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)
        return dt
    dt = run(asyncio.wait_for(go(), timeout=30))
    assert dt < 4, f"status waited {dt:.1f}s behind the job turn"
    assert any("Running:" in t or "Nothing is running." in t
               for t in _sent(app)), _sent(app)
    assert not any("Still on it" in t and "status" in t
                   for t in _sent(app)), _sent(app)
    srv.stop()


def test_bare_stop_with_two_running_asks_which(tmp_path):
    """DG-8: 'stop that' with 2 jobs running said 'Stopped. Nothing got
    started', denying the work. It now asks which one."""
    app, srv = make_app(tmp_path, {
        "front": [], "quick": [],
        "worker": [{"delay": 8, "content": "w1"},
                   {"delay": 8, "content": "w2"}]})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0

    async def go():
        await app.delegate("weather check", "check the weather in pune")
        await app.delegate("bitcoin price", "track the bitcoin price")
        for _ in range(100):
            if len(app.store.running_tasks()) == 2:
                break
            await asyncio.sleep(0.05)
        await app.handle({"text": "stop that", "message_id": 9})
    run(asyncio.wait_for(go(), timeout=30))
    texts = _sent(app)
    assert any("Stop which?" in t for t in texts), texts
    assert not any("Nothing got started" in t for t in texts), texts
    assert len(app.store.running_tasks()) == 2   # nothing cancelled blind
    srv.stop()


def test_stop_with_keep_qualifier_stops_only_the_named(tmp_path):
    """DG-7: 'stop the weather one, keep bitcoin' must stop the weather
    job, keep bitcoin, and confirm both halves."""
    app, srv = make_app(tmp_path, {
        "front": [], "quick": [],
        "worker": [{"delay": 8, "content": "w1"},
                   {"delay": 8, "content": "w2"}]})
    app.cfg.burst_debounce = 0
    app.cfg.chain_hold = 0

    async def go():
        await app.delegate("weather check", "check the weather in pune")
        await app.delegate("bitcoin price", "track the bitcoin price")
        for _ in range(100):
            if len(app.store.running_tasks()) == 2:
                break
            await asyncio.sleep(0.05)
        await app.handle({"text": "stop the weather one, keep bitcoin",
                          "message_id": 9})
    run(asyncio.wait_for(go(), timeout=30))
    texts = _sent(app)
    stop_msgs = [t for t in texts if t.startswith("Stopped:")]
    assert stop_msgs, texts
    assert "weather check" in stop_msgs[0], stop_msgs
    assert "Still running: bitcoin price" in stop_msgs[0], stop_msgs
    left = [t["title"] for t in app.store.running_tasks()]
    assert left == ["bitcoin price"], left
    srv.stop()


def test_prompt_marks_stale_fast_facts():
    """DG-4: a 'current price' answered from a 2-day-old memory fact must
    say so or fetch fresh - pinned at the front prompt."""
    from stick import prompts
    s = prompts.PHONE_OFF + prompts.PHONE_ON
    body = open(os.path.join(os.path.dirname(__file__), "..",
                             "stick", "prompts.py")).read()
    assert "not today" in body and "fetch fresh" in body
    assert "never present a stale value" in body
