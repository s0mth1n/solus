"""Dogfood 12-09 on c60ec85 (DG-1, DG-3, label truncation), exact
sequences with real-chain timing (lane-routed HTTP mock with delay
steps, no stubs)."""
import asyncio
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


ESSAY = ("write a very long detailed essay about the history of "
         "rivers in the indian subcontinent")


def _script():
    return {
        "front": [
            {"tool_calls": [("delegate_task", {
                "title": "bitcoin price",
                "brief": "check the current price of bitcoin"})]},
            {"content": "on it"},
            {"delay": 30, "content": "essay done"}],
        "worker": [{"delay": 30, "content": "91234 USD.\nSTATUS: DONE"}],
        "quick": [{"content": "q"}],
        "briefs": [{"content": "b"}]}


def test_dg1_thanks_during_a_turn_gets_an_instant_reaction(tmp_path):
    """'thanks' mid-turn sat in the burst and chain windows; the only
    line the owner saw was the running turn's stall notice 48s on. A
    thanks bypasses the burst like a command: an instant reaction, no
    text, never the stall line."""
    app, srv = make_app(tmp_path, _script())
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 0
    app.cfg.quick_lane_after = 2

    async def go():
        await app.handle({"text": ESSAY, "message_id": 1})
        await asyncio.sleep(4)          # the long turn is in flight
        await app.handle({"text": "thanks", "message_id": 2})
        for _ in range(100):            # 5s: it must be instant
            if any(m == 2 for m, _ in app.tg.reacts):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError(f"no reaction: {app.tg.reacts}")
        texts = _texts(app)
        assert not any("Still on it" in t for t in texts), texts
        assert not any("Queued" in t for t in texts), texts
    run(asyncio.wait_for(go(), timeout=30))
    srv.stop()


def test_dg3_status_lists_running_and_queued_cleanly(tmp_path):
    """The status answer was garbled: a queued turn read as 'Queued
    behind' the job itself, and the queued work was missing. Status is
    one clean list: 'Running: X. Queued: Y.'"""
    app, srv = make_app(tmp_path, _script())
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 0
    app.cfg.quick_lane_after = 2

    async def go():
        await app.handle({"text": "check the current price of bitcoin",
                          "message_id": 1})
        await asyncio.sleep(1)
        await app.handle({"text": ESSAY, "message_id": 2})
        await asyncio.sleep(4)          # essay turn holds the lock
        await app.handle({"text": "check the weather in pune tomorrow",
                          "message_id": 3})
        await asyncio.sleep(3)          # weather is queued behind it
        await app.handle({"text": "status", "message_id": 4})
        for _ in range(100):
            if any(t.startswith("Running:") for t in _texts(app)):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError(f"no status reply: {_texts(app)}")
    run(asyncio.wait_for(go(), timeout=30))
    srv.stop()
    reply = next(t for t in _texts(app) if t.startswith("Running:"))
    assert "Queued behind" not in reply, reply
    assert "bitcoin price" in reply, reply          # the running task
    assert "essay about the" in reply, reply          # the live turn
    assert "Queued: check the weather in pune tomorrow" in reply, reply
    assert re.match(r"^Running: .+\. Queued: .+\.$", reply), reply


def test_queued_notice_and_labels_clip_at_a_word_edge(tmp_path):
    """Owner-facing job labels were cut mid-word ('weather will be in
    p'). Every label a line quotes is clipped at a word boundary with an
    ellipsis."""
    app, srv = make_app(tmp_path, {
        "front": [{"delay": 30, "content": "essay done"}],
        "quick": [{"content": "q"}]})
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 0
    app.cfg.quick_lane_after = 2

    async def go():
        await app.handle({"text": ESSAY, "message_id": 1})
        await asyncio.sleep(4)
        await app.handle({"text": "check the weather in pune tomorrow",
                          "message_id": 2})
        for _ in range(100):
            if any(t.startswith("Queued") for t in _texts(app)):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError(f"no queued notice: {_texts(app)}")
    run(asyncio.wait_for(go(), timeout=30))
    srv.stop()
    line = next(t for t in _texts(app) if t.startswith("Queued"))
    assert "history of…" in line, line        # clipped at the word edge
    assert "of riv" not in line, line         # never mid-word
    assert line.endswith("done."), line


def test_event_fallback_never_stores_corrections_or_requests(tmp_path):
    """Dogfood 12-09 lost-messages: with the extractor answering
    NOTHING, the event fallback stored raw request and correction text
    as live facts ('write a file with 5 city names', 'actually it lands
    at 7pm') and the junk row superseded the canonical one. Only plain
    dated statements may be kept as written."""
    from solus.agent import _event_sentences
    assert _event_sentences("actually it lands at 7pm") == []
    assert _event_sentences("write a file with 5 city names") == []
    assert _event_sentences("remind me to call the bank at 5pm") == []
    assert _event_sentences("mom's flight lands at 6pm tomorrow") != []

    app, srv = make_app(tmp_path, {"front": []})

    async def nothing(text):
        return {"content": "NOTHING"}
    app._auto_remember_call = nothing
    run(app._auto_remember("actually it lands at 7pm", 2))
    run(app._auto_remember("write a file with 5 city names", 3))
    rows = app.store.db.execute(
        "SELECT text FROM memory").fetchall()
    assert rows == [], [tuple(r) for r in rows]
    srv.stop()
