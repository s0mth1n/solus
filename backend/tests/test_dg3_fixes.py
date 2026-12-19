"""Dogfood 12-09 on c60ec85 (DG-1, DG-3, label truncation), exact
sequences with real-chain timing (lane-routed HTTP mock with delay
steps, no stubs)."""
import asyncio
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_fixes import make_app, run  # noqa: E402


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


# a long ask that is NOT a delegable work request: it makes a slow
# front turn (the fixture every mid-turn scenario here needs)
ESSAY = ("explain the history of rivers in the indian subcontinent "
         "with a very long detailed answer?")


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


@pytest.mark.parametrize("ack", ["thanks", "ok", "got it"])
def test_dg1_thanks_during_a_turn_gets_an_instant_reaction(tmp_path, ack):
    """An ack mid-turn sat in the burst and chain windows; the only line the
    owner saw was the running turn's stall notice 48s on. A thanks bypasses
    the burst like a command: an instant reaction, no text, never the stall
    line.

    The whole ack family is the same shape (12-19): the gate that asks the
    steer judge first excluded "thanks" and not "ok" or "got it", and this was
    the only test on that path, so the family had no test at all. Each ack is
    a case here now."""
    app, srv = make_app(tmp_path, _script())
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 0
    app.cfg.quick_lane_after = 2

    async def go():
        await app.handle({"text": ESSAY, "message_id": 1})
        await asyncio.sleep(4)          # the long turn is in flight
        await app.handle({"text": ack, "message_id": 2})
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
            if any(t.startswith("Here is what") for t in _texts(app)):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError(f"no status reply: {_texts(app)}")
    run(asyncio.wait_for(go(), timeout=30))
    srv.stop()
    # the shape changed on purpose (row: what are you working on, as a
    # tree): what this test protects is unchanged - the running task, the
    # live turn, and the queued work all named, one per line
    reply = next(t for t in _texts(app) if t.startswith("Here is what"))
    assert "Queued behind" not in reply, reply
    assert "bitcoin price" in reply, reply          # the running task
    assert "history of rivers" in reply, reply        # the live turn
    assert "Queued: check the weather in pune tomorrow" in reply, reply
    assert re.match(r"^Here is what I am on:\n(- .+\n)+", reply), reply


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
        # THE NOTICE IS A TIMER NOW (12-15), not an immediate send: it goes
        # out only if the message is still waiting after _QUEUE_NOTICE_AFTER
        # (4s), so a message answered at once never gets one. This loop used
        # to allow 5s, which was enough when the notice was sent the instant
        # the lock was found held, and is not enough now. The clipping this
        # test exists for is unchanged - the line it eventually prints still
        # ends "subcontinent….".
        for _ in range(400):
            if any(t.startswith("Queued") for t in _texts(app)):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError(f"no queued notice: {_texts(app)}")
    run(asyncio.wait_for(go(), timeout=30))
    srv.stop()
    line = next(t for t in _texts(app) if t.startswith("Queued"))
    # names the queued message AND the running job, each word-edge clipped
    assert line.startswith(
        "Queued: check the weather in pune tomorrow. Running: "), line
    assert "subcontinent…" in line, line      # clipped at the word edge
    assert "subcontinent with" not in line, line   # never mid-word
    assert line.endswith("."), line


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


def test_bare_ack_during_a_turn_is_a_reaction_never_a_turn(tmp_path):
    """'ok' / 'got it' waited behind a long job for a full front call.
    A bare ack is an instant reaction and a history row, no model call."""
    app, srv = make_app(tmp_path, {
        "front": [{"delay": 30, "content": "essay done"}],
        "quick": [{"content": "q"}]})
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 0
    app.cfg.quick_lane_after = 2

    async def go():
        await app.handle({"text": ESSAY, "message_id": 1})
        await asyncio.sleep(4)          # the long turn is in flight
        await app.handle({"text": "got it", "message_id": 2})
        for _ in range(100):            # 5s: it must be instant
            if any(m == 2 for m, _ in app.tg.reacts):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError(f"no reaction: {app.tg.reacts}")
        assert not _texts(app), _texts(app)      # no text reply
    run(asyncio.wait_for(go(), timeout=30))
    srv.stop()
    assert len(srv.requests) == 1        # only the essay's own call


def test_quick_question_side_lanes_behind_a_queue(tmp_path):
    """A trivial question waited 152s+ behind two queued jobs: the
    running turn was still young, so the quick-lane age gate turned it
    away into the queue. With a queue waiting, the age gate drops."""
    app, srv = make_app(tmp_path, {
        "front": [{"delay": 30, "content": "essay done"}],
        "quick": [{"content": "82.4F"}]})
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 0
    app.cfg.quick_lane_after = 30        # a young turn still side-lanes

    async def go():
        await app.handle({"text": ESSAY, "message_id": 1})
        await asyncio.sleep(1.5)         # turn younger than the gate
        await app.handle({"text": "check the weather in pune tomorrow",
                          "message_id": 2})    # queues behind the turn
        await asyncio.sleep(0.5)
        await app.handle({"text": "28C in F", "message_id": 3})
        for _ in range(200):
            if any("82.4F" in t for t in _texts(app)):
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f"no quick answer: {_texts(app)}")
    run(asyncio.wait_for(go(), timeout=30))
    srv.stop()


def test_thanks_during_work_gets_an_instant_visible_line(tmp_path):
    """DG-1 live: the bare reaction never showed in the app history, so
    the running turn's stall line read as the thanks's reply. With work
    in flight a thanks gets an instant short line naming the work."""
    app, srv = make_app(tmp_path, {
        "front": [{"delay": 30, "content": "essay done"}],
        "quick": [{"content": "q"}]})
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 0

    async def go():
        await app.handle({"text": ESSAY, "message_id": 1})
        await asyncio.sleep(4)
        await app.handle({"text": "thanks", "message_id": 2})
        for _ in range(100):
            if any("Any time - still on:" in t for t in _texts(app)):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError(f"no instant line: {_texts(app)}")
    run(asyncio.wait_for(go(), timeout=30))
    srv.stop()
    line = next(t for t in _texts(app) if "Any time - still on:" in t)
    assert "history of rivers" in line, line
    assert any(m == 2 for m, _ in app.tg.reacts)


def test_idle_stream_is_cut_and_fails_over(tmp_path):
    """A provider that opens a stream then goes quiet held the turn for
    the whole call cap. The idle watchdog cancels it in seconds and the
    chain fails over."""
    import time as _time
    app, srv = make_app(tmp_path, {"front": []})
    p = app.cfg.providers[0]

    async def hung(*a, **k):
        k["first_byte"].set()           # headers landed, then silence
        await asyncio.sleep(60)
        return {"content": "never"}
    app.llm._call = hung
    p.first_byte_timeout = 1
    t0 = _time.monotonic()
    try:
        run(app.llm._call_timed(p, [{"role": "user", "content": "hi"}],
                                None, None, on_delta=lambda d: None))
        raise AssertionError("the hung call returned")
    except asyncio.TimeoutError:
        pass
    srv.stop()
    assert _time.monotonic() - t0 < 14


def test_work_request_never_waits_behind_a_long_turn(tmp_path):
    """Front-chain concurrency (dogfood 12-09: two jobs took 7 minutes
    serially, later messages sat 7+ minutes): a clear NEW work request
    sent mid-turn becomes a task and is acked in seconds - no queued
    notice, no wait for the running turn."""
    app, srv = make_app(tmp_path, {
        "front": [{"delay": 20, "content": "essay done"}],
        "quick": [{"content": "q"}],
        "worker": [{"content": "pdf done\nSTATUS: DONE"}],
        "briefs": [{"content": "b"}]})
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 0
    app.cfg.quick_lane_after = 2

    async def go():
        await app.handle({"text": ESSAY, "message_id": 1})
        await asyncio.sleep(3)
        t0 = asyncio.get_running_loop().time()
        await app.handle({"text": "download my hdfc bank statement pdf",
                          "message_id": 2})
        # a fragment-shaped work request probes briefly for the rest of
        # the thought (12-16), so it is delegated within seconds - never
        # after the essay, and never held for a full stop
        for _ in range(160):
            if any(m == 2 for m, _ in app.tg.reacts) or any(
                    "hdfc" in (r["title"] or "").lower()
                    for r in app.store.db.execute(
                        "SELECT title FROM tasks").fetchall()):
                break
            await asyncio.sleep(0.05)
        dt = asyncio.get_running_loop().time() - t0
        assert dt < 8, dt      # delegated in seconds, not after the essay
    run(asyncio.wait_for(go(), timeout=40))
    srv.stop()
    texts = _texts(app)
    rows = app.store.db.execute("SELECT title FROM tasks").fetchall()
    assert any("hdfc" in r["title"].lower() for r in rows), texts
    assert not any(t.startswith("Queued:") for t in texts), texts
    assert any(m == 2 for m, _ in app.tg.reacts), app.tg.reacts


def test_overlapping_work_request_stays_serial(tmp_path):
    """Steer safety: a work-shaped message sharing a content word with
    the running turn could be aimed at it - it keeps the serial path
    (queued notice, then its own turn), never a parallel task that
    skips the steer checks."""
    app, srv = make_app(tmp_path, {
        "front": [{"delay": 15, "content": "essay done"}],
        "quick": [{"content": "q"}],
        "worker": [{"content": "pdf done\nSTATUS: DONE"}],
        "briefs": [{"content": "b"}]})
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 0
    app.cfg.quick_lane_after = 2

    async def go():
        await app.handle({"text": ESSAY, "message_id": 1})
        await asyncio.sleep(3)
        await app.handle({"text": "download the rivers summary as a pdf",
                          "message_id": 2})
    run(asyncio.wait_for(go(), timeout=60))
    srv.stop()
    texts = _texts(app)
    assert any(t.startswith("Queued: download the rivers summary")
               for t in texts), texts


def test_nowait_delegate_yields_to_a_running_tasks_words(tmp_path):
    """The lock-free fast path must yield to a RUNNING TASK's words, not
    only the live turn's: a work request naming the running task's
    subject keeps the serial path (queued notice)."""
    app, srv = make_app(tmp_path, {
        "front": [{"delay": 15, "content": "essay done"}],
        "quick": [{"content": "q"}],
        "worker": [{"delay": 30, "content": "91234\nSTATUS: DONE"}],
        "briefs": [{"content": "b"}]})
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 0
    app.cfg.quick_lane_after = 2

    async def go():
        await app.handle({"text": ESSAY, "message_id": 1})
        await asyncio.sleep(1)
        await app.delegate("bitcoin price", "check the current price of "
                           "bitcoin in usd", origin=11)
        await asyncio.sleep(1)
        await app.handle({"text": "download the bitcoin chart as a pdf",
                          "message_id": 2})
    run(asyncio.wait_for(go(), timeout=60))
    srv.stop()
    texts = _texts(app)
    assert any(t.startswith("Queued: download the bitcoin chart")
               for t in texts), texts


def test_sb4b_queued_quick_question_is_answered(tmp_path):
    """SB-4b live repro: a one-liner 3s behind a long job got the queued
    notice and was never answered (no '1989' in history after 14+ min).
    When the side lane declines (DEFER, or a timeout on a wedged chain),
    the queued turn must still run and answer when its turn comes."""
    app, srv = make_app(tmp_path, {
        # KEYED (12-17): "essay done" trips the claim-without-call retry, so
        # the essay turn makes two calls. As one list, its retry ate the 1989
        # answer written for the queued question and that turn got the step
        # repeated - green only because the repeated text was the right text.
        "front": {1: [{"delay": 15, "content": "essay done"},
                      {"content": "essay done"}],
                  2: [{"content": "It fell in 1989."}]},
        "quick": [{"content": "DEFER"}],   # the lane declines: wedged chain
        "briefs": [{"content": "b"}]})
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 0
    app.cfg.quick_lane_after = 2

    async def go():
        await app.handle({"text": ESSAY, "message_id": 1})
        await asyncio.sleep(3)
        await app.handle({"text": "when did the berlin wall fall",
                          "message_id": 2})
        for _ in range(400):
            if any("1989" in t for t in _texts(app)):
                break
            await asyncio.sleep(0.1)
        else:
            raise AssertionError(
                f"queued quick question lost: {_texts(app)}")
    run(asyncio.wait_for(go(), timeout=60))
    srv.stop()
    texts = _texts(app)
    assert any(t.startswith("Queued:") for t in texts), texts


def test_sb4b_parked_turn_surfaces_and_never_lost(tmp_path, monkeypatch):
    """SB-4b root cause: with every provider cooling, the berlin-wall
    one-liner parked on a bare QUEUED reaction and said nothing for 14+
    minutes. A long park names the wait at once; when no model frees up
    the surfacing note lands; and a parked turn that breaks for another
    reason becomes a resumable dropped turn, never a silent loss."""
    import solus.agent as A
    real_sleep = asyncio.sleep

    async def fast(t, *a, **k):
        await real_sleep(0)
    monkeypatch.setattr(A.asyncio, "sleep", fast)
    app, srv = make_app(tmp_path, {
        "front": [{"status": 429, "headers": {"Retry-After": "45"}}] * 20,
        "quick": [{"status": 429, "headers": {"Retry-After": "45"}}] * 4,
        "memory": [{"content": "NOTHING"}] * 6})
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 0

    async def go():
        await app.handle({"text": "when did the berlin wall fall",
                          "message_id": 1})
        for _ in range(200):
            if any("still rate-limited" in b
                   for k, b in app.tg.sent if k == "text"):
                break
            await real_sleep(0.05)
        else:
            raise AssertionError(f"no surfacing note: {app.tg.sent}")
    run(asyncio.wait_for(go(), timeout=30))
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert any("rate-limited right now" in t for t in texts), texts
    assert any("still rate-limited" in t for t in texts), texts
    assert any(m == 1 for m, _ in app.tg.reacts), app.tg.reacts

    # a parked turn that breaks for another reason surfaces resumable
    app.tg.sent.clear()

    async def boom(*a, **k):
        raise ValueError("kaboom")
    monkeypatch.setattr(app, "_front_turn", boom)
    run(app._queued_retry("when did the berlin wall fall", None, 1))
    texts = [b for k, b in app.tg.sent if k == "text"]
    assert any("say 'retry'" in t for t in texts), texts
    import json as _json
    assert _json.loads(app.store.kv_get("dropped_turn"))["text"] == \
        "when did the berlin wall fall"
    srv.stop()


def test_dg3_two_job_status_reads_straight(tmp_path):
    """Dogfood's exact two-job repro: bitcoin job, +20s 'also check
    what the weather will be in pune tomorrow', +8s 'what are you
    working on right now'. Status must read straight from the task
    table and the queue: Running: A. Queued: B. No model-written line."""
    app, srv = make_app(tmp_path, {
        "front": [
            {"delay": 20, "tool_calls": [("delegate_task", {
                "title": "bitcoin price",
                "brief": "check the current price of bitcoin in usd"})]},
            {"content": "on it"},
            {"content": "It is sunny."}],
        "worker": [{"delay": 30, "content": "91234.\nSTATUS: DONE"}],
        "quick": [{"content": "q"}],
        "briefs": [{"content": "b"}]})
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 0
    app.cfg.quick_lane_after = 2

    async def go():
        await app.handle({"text": "check the current price of bitcoin "
                                  "in usd", "message_id": 1})
        await asyncio.sleep(5)
        await app.handle({"text": "also check what the weather will be "
                                  "in pune tomorrow", "message_id": 2})
        await asyncio.sleep(3)
        await app.handle({"text": "what are you working on right now",
                          "message_id": 3})
        for _ in range(100):
            if any(t.startswith("Here is what") for t in _texts(app)):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError(f"no status reply: {_texts(app)}")
        # THE QUEUED NOTICE IS A TIMER NOW (12-15), not an immediate
        # send: it goes out 4s after the message is queued, so here it
        # lands at +9.0s, AFTER the status reply this test asks for
        # (+8.0s). This used to assert the notice as texts[0] and the
        # status second; the timer flipped the order. What the test is
        # for - the status reads straight, the notice names both jobs -
        # is unchanged.
        for _ in range(200):
            if any(t.startswith("Queued:") for t in _texts(app)):
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError(f"no queued notice: {_texts(app)}")
        await asyncio.sleep(1)
    run(asyncio.wait_for(go(), timeout=40))
    srv.stop()
    texts = _texts(app)
    # the shape changed on purpose (row: what are you working on, as a
    # tree); what it protects - the running job and the queued one, both
    # named, no "nothing" line - is unchanged
    reply = next(t for t in texts if t.startswith("Here is what"))
    assert "bitcoin" in reply, reply
    assert "Queued: also check what the weather will be in pune " \
           "tomorrow" in reply, reply
    assert not any("nothing" in t.lower() for t in texts), texts
    # exactly the status reply + the queued notice, no third line yet
    assert len(texts) == 2, texts
    # the notice names the queued message AND the running job
    notice = next(t for t in texts if t.startswith("Queued:"))
    assert notice.startswith(
        "Queued: also check what the weather will be in pune tomorrow"), texts
    assert ". Running: check the current price of bitcoin in usd." \
           in notice, texts


def test_a_single_provider_retry_says_it_is_still_rate_limited(tmp_path,
                                                               monkeypatch):
    """Main 12-16, after b91fa6f: the only provider is never benched, so a
    429 retries in place and the turn never parks. That keeps the app able
    to recover the moment the limit clears, but it must not be silent: a
    retry that runs past a couple of seconds says the same thing the park
    path says, once for the wait, and says nothing once it succeeds."""
    import solus.llm as L
    import solus.agent as A
    real_sleep = asyncio.sleep

    async def fast(t, *a, **k):
        await real_sleep(0)
    monkeypatch.setattr(A.asyncio, "sleep", fast)
    # the retry's own wait is a random 2-5s: pin the top of the window so
    # the note is a fact of this test and not of the draw
    monkeypatch.setattr(L.random, "random", lambda: 1.0)
    app, srv = make_app(tmp_path, {"front": [
        {"status": 429, "headers": {"Retry-After": "3"}},
        {"content": "The wall came down in 1989."}]})
    app.cfg.burst_debounce = 1
    app.cfg.chain_hold = 0

    async def go():
        await app.handle({"text": "when did the berlin wall fall",
                          "message_id": 1})
        for _ in range(300):
            if any("rate-limited" in b for k, b in app.tg.sent if k == "text"):
                break
            await real_sleep(0.05)
        for _ in range(300):
            if any("1989" in b for k, b in app.tg.sent if k == "text"):
                break
            await real_sleep(0.05)
        await real_sleep(0.2)
    run(asyncio.wait_for(go(), timeout=30))
    srv.stop()
    texts = [b for k, b in app.tg.sent if k == "text"]
    notes = [t for t in texts if "rate-limited" in t]
    assert notes, texts                       # he is told while it retries
    assert len(notes) == 1, notes             # once for the wait, not per try
    assert any("1989" in t for t in texts), texts   # and the answer lands
