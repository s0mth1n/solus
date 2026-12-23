"""What a schedule card is FOR, by main's ruling of 12-11.

A card protects him from acting beyond what he asked:
1. the action reaches another person -> ALWAYS a card, even when he asked
   for it in so many words, because an error there is visible to someone
   else and cannot be taken back;
2. the action goes beyond what his words named -> a card;
3. his words named it and it only affects him -> NO card, because tapping
   to approve his own sentence is the over-correction that makes the
   product annoying.

Plus: the owner's own surface (schedule_from_text, the app API) is never
gated, because that is him scheduling it.
"""
import asyncio
import json

import pytest

from evals.env import Env


def _run(coro):
    """One coroutine, one loop of its own.

    The thread's current event loop is whatever an earlier test left behind,
    and a test that ran before this one with asyncio.run() leaves none at all
    - which is how a file that passes on its own failed in a full run.
    """
    return asyncio.run(coro)


async def _with_app(fn):
    env = Env()
    app = env.build([])
    await env.start()
    try:
        return await fn(env, app)
    finally:
        try:
            await env.stop()
        except Exception:
            pass


async def _gated(env, app, turn, when, text):
    """Call schedule_gated inside a turn, returning (cards, rows)."""
    from stick.agent import _TURN_TEXT

    async def go():
        tok = _TURN_TEXT.set(turn)
        seen = len(env.approvals())
        task = asyncio.create_task(
            app.schedule_gated(when, text, None))
        for _ in range(40):
            await asyncio.sleep(0.05)
            if task.done() or len(env.approvals()) > seen:
                break
        cards = len(env.approvals()) - seen
        rows = [r["text"] for r in app.store.schedules_all()]
        if not task.done():
            task.cancel()
            try:
                await task
            except BaseException:
                pass
        _TURN_TEXT.reset(tok)
        return cards, rows
    return await asyncio.wait_for(go(), 30)


def test_an_outward_facing_schedule_is_always_carded():
    async def go():
        env, app = None, None
        async def inner(e, a):
            return await _gated(e, a, "email my boss the report every morning",
                                "daily 08:00", "email the report to my boss")
        return await _with_app(inner)
    cards, rows = asyncio.run(go())
    assert cards == 1, "an outward-facing schedule raised no card"
    assert rows == [], "it exists before he said yes"


def test_his_own_read_only_schedule_is_not_carded():
    async def go():
        async def inner(e, a):
            return await _gated(
                e, a, "and every morning summarize the news at 9am",
                "daily 09:00", "summarize the news")
        return await _with_app(inner)
    cards, rows = asyncio.run(go())
    assert cards == 0, "a card for a read-only job his own words named"
    assert rows == ["summarize the news"], rows


def test_a_self_addressed_send_is_still_his_own_inbox():
    from stick.agent import _OUTWARD_ACTION
    assert not _OUTWARD_ACTION.search("text me the news")
    assert not _OUTWARD_ACTION.search("send me the summary")
    assert _OUTWARD_ACTION.search("email the report to my boss")
    assert _OUTWARD_ACTION.search("send the summary to the team")


def test_the_owners_own_surface_is_never_gated():
    async def go():
        async def inner(e, a):
            a.schedule_from_text("daily 10:00", "water the plants")
            return [r["text"] for r in a.store.schedules_all()], len(e.approvals())
        return await _with_app(inner)
    rows, cards = asyncio.run(go())
    assert rows == ["water the plants"], rows
    assert cards == 0, "his own scheduling was gated"


# ---- REG-670: an approval that cannot create its row is never spent
# silently. He taps approve, the process dies before the row is written,
# boot recovery closes the card, nothing fires, and nobody tells him.

def test_an_approved_schedule_is_journalled_before_its_row(monkeypatch):
    """The journal is written BEFORE the write, so a death in between
    leaves a record that a row is owed. Removing that line makes this
    fail with 'null': the approval would be spent and nothing recorded."""
    async def go():
        async def inner(e, a):
            from stick.agent import _TURN_TEXT

            def boom(*_a, **_k):
                # SYNC on purpose: the real call goes through
                # asyncio.to_thread, so a coroutine here would be returned
                # and never awaited - the pin would pass for the wrong
                # reason (it did, once)
                raise RuntimeError("the process died before the row")

            monkeypatch.setattr(a, "schedule_from_text", boom)
            tok = _TURN_TEXT.set("and every morning summarize the news at 9am")
            try:
                with pytest.raises(RuntimeError):
                    await a.schedule_gated("daily 09:00", "summarize the news",
                                           None)
            finally:
                _TURN_TEXT.reset(tok)
            return (a.store.kv_get("sched_approved_pending", "null"),
                    [r["text"] for r in a.store.schedules_all()])
        return await _with_app(inner)
    pending, rows = asyncio.run(go())
    assert rows == [], rows
    assert "summarize the news" in pending, (
        "the approval was spent and nothing recorded that its row was owed")


def test_boot_completes_a_schedule_whose_row_was_never_written():
    """Removing _complete_pending_schedule (or its call at boot) makes this
    fail with no row: the card is closed at boot and nothing ever fires."""
    async def go():
        async def inner(e, a):
            a.store.kv_set("sched_approved_pending", json.dumps({
                "when": "daily 09:00", "text": "summarize the news",
                "ts": 1.0}))
            out = a._complete_pending_schedule()
            return (out, [r["text"] for r in a.store.schedules_all()],
                    a.store.kv_get("sched_approved_pending", "null"))
        return await _with_app(inner)
    out, rows, left = asyncio.run(go())
    assert rows == ["summarize the news"], rows
    assert "scheduled" in out, out
    assert left == "null", "the journal was not cleared after the row landed"
