"""His 8 December direction: Solus handles a burst of short messages and
redirects a running agent to the latest message, the way a person texting
does, instead of queueing five replies to five stale messages.

Four behaviours, end to end through the shared front door (`handle`):

1. three short messages within a few seconds produce one coherent reply
   that answers the latest, not three replies racing each other;
2. a message that arrives while a task is running redirects that task -
   the running work is steered, not finished on the old ask and then
   started again;
3. a genuine correction supersedes the earlier one: the note reaches the
   running work exactly once and no stale answer lands afterwards;
4. nothing is dropped - a message that is not a redirect is still
   answered, in arrival order.

The steering judge itself has its own tests (test_core: empty content,
AMEND/NEW, vetoes); these tests pin what happens to the message once the
judge says AMEND, so the judge is patched to a deterministic answer.
"""
import asyncio
import time

from test_core import make_app, run


def _front_calls(srv, needle: str) -> list:
    out = []
    for r in srv.requests:
        blob = " ".join(str(m.get("content", ""))
                        for m in (r.get("messages") or []))
        if needle in blob:
            out.append(blob)
    return out


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _count_turns(app):
    """How many front turns the app actually ran: the behaviour under test
    is 'one turn', not 'one model request' (history repeats the text)."""
    seen = {"n": 0}
    orig = app._turn

    async def _counted(item):
        seen["n"] += 1
        return await orig(item)
    app._turn = _counted
    return seen


def _wait_for(pred, tries=400, gap=0.05):
    async def _w():
        for _ in range(tries):
            if pred():
                return True
            await asyncio.sleep(gap)
        return False
    return _w()


def test_three_short_messages_get_one_reply(tmp_path):
    """A burst of three fragments is one turn: one model call carrying all
    three, one reply, and it answers the latest fragment."""
    app, srv = make_app(tmp_path, {
        "front": [{"content": "Acer Swift 3 - one answer."}] * 6,
        "worker": [{"content": "done"}]})
    app.cfg.burst_debounce = 0.5
    app.cfg.chain_hold = 0.5
    app.cfg.chain_max_hold = 4.0
    turns = _count_turns(app)

    async def go():
        await app._route({"text": "research laptops under 60k",
                          "message_id": 1})
        await asyncio.sleep(0.05)
        await app._route({"text": "and compare battery life",
                          "message_id": 2})
        await asyncio.sleep(0.05)
        await app._route({"text": "pick one for me", "message_id": 3})
        assert await _wait_for(lambda: app.tg.sent)
        await asyncio.sleep(0.6)      # nothing else may follow
    run(asyncio.wait_for(go(), timeout=60))

    assert turns["n"] == 1, f"three fragments made {turns['n']} turns"
    calls = _front_calls(srv, "laptops")
    assert calls, "the burst never reached the model"
    merged = calls[-1]
    for frag in ("laptops under 60k", "battery life", "pick one for me"):
        assert frag in merged, frag
    texts = _texts(app)
    assert len(texts) == 1, texts      # one reply, not three racing
    srv.stop()


def test_a_message_during_a_running_task_redirects_it(tmp_path):
    """The message that arrives mid-run is handed to the work in flight:
    the worker's next step carries it, no second task is started, and the
    run ends once, on the amended ask."""
    app, srv = make_app(tmp_path, {
        "front": [
            {"tool_calls": [("delegate_task", {
                "title": "pune weather",
                "brief": "check the weather in pune"})]},
            {"content": "on it"}],
        "worker": [
            {"delay": 0.8,
             "tool_calls": [("write_file", {"path": "w.txt",
                                            "content": "step one"})]},
            {"delay": 0.2, "content": "bangalore: 24C\nSTATUS: DONE"}]})

    async def amend(text, task):
        return True

    app._is_steer = amend

    async def go():
        turn = asyncio.create_task(app.handle(
            {"text": "check the weather in pune", "message_id": 1}))
        # the task exists and the worker is inside its first step
        assert await _wait_for(lambda: app.store.tasks())
        await asyncio.sleep(0.2)
        await app.handle({"text": "actually check bangalore not pune",
                          "message_id": 2})
        await asyncio.wait_for(turn, timeout=30)
        assert await _wait_for(
            lambda: all(r["status"] != "running" for r in app.store.tasks()))
    run(asyncio.wait_for(go(), timeout=60))

    rows = app.store.tasks()
    assert len(rows) == 1, [dict(r) for r in rows]   # steered, not restarted
    # the amendment reached the run in flight
    assert _front_calls(srv, "Update from the owner"), \
        "the running worker never saw the redirect"
    assert "bangalore" in " ".join(_front_calls(srv, "Update from the owner"))
    assert (2, "\U0001f44d") in app.tg.reacts       # steering absorbed
    srv.stop()


def test_a_correction_lands_once_and_no_stale_answer_follows(tmp_path):
    """A correction is not a fragment of the conversation that produced it:
    it reaches the running task exactly once (a later step must not replay
    it), and the run's one answer is the amended one."""
    app, srv = make_app(tmp_path, {
        "front": [
            {"tool_calls": [("delegate_task", {
                "title": "backup comparison",
                "brief": "compare restic and borg"})]},
            {"content": "on it"}],
        "worker": [
            {"delay": 0.6,
             "tool_calls": [("write_file", {"path": "a.txt",
                                            "content": "restic vs borg"})]},
            {"delay": 0.6,
             "tool_calls": [("write_file", {"path": "b.txt",
                                            "content": "kopia"})]},
            {"content": "Kopia wins.\nSTATUS: DONE"}]})

    async def amend(text, task):
        return True

    app._is_steer = amend

    async def go():
        turn = asyncio.create_task(app.handle(
            {"text": "compare restic and borg", "message_id": 1}))
        assert await _wait_for(lambda: app.store.tasks())
        await asyncio.sleep(0.1)
        await app.handle({"text": "actually Kopia not Borg", "message_id": 2})
        await asyncio.wait_for(turn, timeout=30)
        assert await _wait_for(
            lambda: all(r["status"] != "running" for r in app.store.tasks()))
    run(asyncio.wait_for(go(), timeout=60))

    # lands once: the worker's context carries it once, on every later
    # step, and the note store is drained (never re-delivered as a new
    # update at each step)
    last = srv.requests[-1]
    body = " ".join(str(m.get("content", "")) for m in (last.get("messages") or []))
    assert "Update from the owner" in body, "the correction never reached the run"
    assert body.count("actually Kopia not Borg") == 1, \
        f"the correction sits {body.count('actually Kopia not Borg')}x in context"
    rows = app.store.tasks()
    assert len(rows) == 1, [dict(r) for r in rows]
    # nothing stale lands: one task, one answer
    assert rows[0]["status"] == "done"
    srv.stop()


def test_a_message_that_is_not_a_redirect_is_still_answered_in_order(
        tmp_path):
    """Nothing is dropped: a second complete request sent while the first
    turn is still running is answered after it, in arrival order."""
    app, srv = make_app(tmp_path, {
        "front": [{"delay": 1.0, "content": "rivers, answered."},
                  {"content": "tokyo, answered."}],
        "worker": [{"content": "done"}]})
    app.cfg.burst_debounce = 0.2
    app.cfg.chain_hold = 0.4

    async def go():
        await app._route({"text": "explain the history of rivers in india "
                                  "in detail?", "message_id": 1})
        await asyncio.sleep(0.4)      # the first turn is running now
        await app._route({"text": "what is the time in tokyo now?",
                          "message_id": 2})
        assert await _wait_for(lambda: len(_texts(app)) >= 2, tries=600)
    run(asyncio.wait_for(go(), timeout=60))

    texts = _texts(app)
    assert len(texts) >= 2, texts
    assert texts[0].startswith("rivers"), texts      # arrival order
    assert "tokyo" in texts[1].lower(), texts
    srv.stop()


# Regression cases for request fragments that were incorrectly split into
# their own turns by the two-full-asks rule.
def test_incomplete_openers_and_middle_fragments_stay_one_group():
    from solus.agent import _burst_groups

    examples = [
        ["i need", "a pdf comparing", "restic and borg"],
        ["can you", "make a pdf comparing", "restic and borg"],
        ["make me", "a pdf comparing", "restic and borg"],
        ["please", "make me a pdf comparing", "restic and borg"],
        ["i need", "a pdf comparing restic and borg"],
    ]
    for fragments in examples:
        items = [{"text": text, "_burst_ts": float(i)}
                 for i, text in enumerate(fragments)]
        groups = _burst_groups(items)
        assert [[item["text"] for item in group] for group in groups] == [
            fragments
        ], fragments


def test_two_complete_messages_in_one_burst_both_get_replies(tmp_path):
    app, srv = make_app(tmp_path, {
        "front": [{"content": "Pune forecast reply."},
                  {"content": "2 plus 2 is 4."}],
        "worker": [{"content": "done"}],
    })
    app.cfg.burst_debounce = 30.0
    app.cfg.chain_hold = 0.0
    app.cfg.chain_max_hold = 0.0

    async def go():
        await app._route({"text": "what is the weather in Pune?",
                          "message_id": 41})
        await app._route({"text": "what is 2 + 2?", "message_id": 42})
        for _ in range(200):
            if len(app._burst) == 2:
                break
            await asyncio.sleep(0.01)
        assert len(app._burst) == 2
        if app._burst_task:
            app._burst_task.cancel()
        await app._flush_burst(0)
        for _ in range(500):
            if len(_texts(app)) >= 2:
                return
            await asyncio.sleep(0.01)
        raise AssertionError(f"second complete turn got no reply: {_texts(app)}")

    run(asyncio.wait_for(go(), timeout=15))
    texts = _texts(app)
    assert len(texts) == 2, texts
    assert "Pune forecast" in texts[0], texts
    assert "2 plus 2" in texts[1], texts
    assert len(srv.requests) == 2, srv.requests
    srv.stop()


def test_stop_it_is_answered_without_waiting_for_the_burst_window(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.burst_debounce = 30.0
    app.cfg.chain_hold = 30.0

    async def go():
        await app._route({"text": "stop it", "message_id": 51})
        for _ in range(100):
            if _texts(app):
                return
            await asyncio.sleep(0.01)
        raise AssertionError("'stop it' waited for the burst window")

    run(asyncio.wait_for(go(), timeout=2))
    assert _texts(app)
    srv.stop()


def test_status_is_answered_without_waiting_for_the_burst_window(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.burst_debounce = 30.0
    app.cfg.chain_hold = 30.0

    async def go():
        await app._route({"text": "status", "message_id": 52})
        for _ in range(100):
            if _texts(app):
                return
            await asyncio.sleep(0.01)
        raise AssertionError("'status' waited for the burst window")

    run(asyncio.wait_for(go(), timeout=2))
    assert _texts(app)
    srv.stop()


def test_fragmented_pdf_request_runs_as_one_turn_and_reply(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.cfg.burst_debounce = 30.0
    app.cfg.chain_hold = 0.0
    app.cfg.chain_max_hold = 0.0
    handled = []

    async def answer(item):
        handled.append(item)
        await app._say("one coherent reply", reply_to=item.get("message_id"))

    app._turn = answer

    async def go(parts):
        for i, text in enumerate(parts, 1):
            await app._route({"text": text, "message_id": 100 + i})
        for _ in range(200):
            if len(app._burst) == len(parts):
                break
            await asyncio.sleep(0.01)
        assert len(app._burst) == len(parts)
        if app._burst_task:
            app._burst_task.cancel()
        await app._flush_burst(0)
        for _ in range(200):
            if handled:
                return
            await asyncio.sleep(0.01)
        raise AssertionError("fragmented request never reached a turn")

    parts = ["i need", "a pdf comparing", "restic and borg"]
    run(asyncio.wait_for(go(parts), timeout=10))
    assert len(handled) == 1, [item.get("text") for item in handled]
    assert "[3 messages, one thought]" in handled[0]["text"]
    assert all(part in handled[0]["text"] for part in parts)
    assert _texts(app) == ["one coherent reply"]
    srv.stop()
