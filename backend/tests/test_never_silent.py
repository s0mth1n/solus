"""A delegated ask always answers.

THE PROMISE IS TWO-SIDED (main 12-17). He asks for work and silence is never
an outcome. What he reads depends on which finishes first:
  - a FAST task, one whose answer beats the ack's hold, says ONE line and it
    is the answer: the armed ack is dropped when the result comes into hand,
    so a five-second job does not cost two messages (5cb4a761);
  - a SLOW task says the ack, then the answer, and never the ack after the
    answer.

This file used to say "one short line tells him it started, and a result or a
plain failure line ends it" - true on 12-16, replaced by the defer-and-drop
change, and every test here went red holding the old promise. The ack line is
our words for the work and never his own sentence handed back; that rule is
pinned once, in test_the_ack_names_the_work_and_never_echoes_his_sentence,
rather than in every behaviour test below.

Every test here drives the real front door (`app.handle`) with a scripted
model and a fake Telegram, the way the app's other behaviour tests do, and
pins the exact text he receives.
"""

import asyncio

import pytest

from test_core import make_app, run
from stick import telegram as T

ASK = "research the best llm apis and compare them"
ACK = "Researching that now."


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _edits(app):
    return [b for k, b in app.tg.sent if k == "edit"]


def _quiet_front(n=8):
    """The front lane answers only where a test does not care what it says."""
    return [{"content": "?"} for _ in range(n)]


async def _await_finished(app, limit=600):
    for _ in range(limit):
        rows = app.store.tasks()
        if rows and rows[0]["status"] != "running":
            return rows[0]
        await asyncio.sleep(0.05)
    raise AssertionError("the task never finished")


def _drive(app, message, message_id=1, delivery=True):
    """Send one message through the front door and wait for the work to end."""

    async def go():
        loop = asyncio.create_task(app._delivery_loop()) if delivery else None
        try:
            await app.handle({"text": message, "message_id": message_id})
            await _await_finished(app)
            await asyncio.sleep(0.4)
        finally:
            if loop is not None:
                loop.cancel()

    run(asyncio.wait_for(go(), timeout=90))


# ---------- 1. a delegated ask that completes ----------

def test_a_delegated_ask_that_completes_acks_then_answers(tmp_path):
    """The ack is its own message and nothing is edited to a state word.

    The old assertion here encoded the earlier shape, where a synthesized
    "Researching that now" line was posted first and then edited to
    "Researching that now - done." when the answer landed. That line is
    gone: the receipt is the ack, sent as its own message, and it is not
    rewritten to announce a state.
    """
    script = {"front": _quiet_front(),
              "worker": [{"content": "Anthropic leads on long context; OpenAI "
                                     "on tooling.\nSTATUS: DONE"}]}
    app, srv = make_app(tmp_path, script)
    try:
        _drive(app, ASK)
        texts = _texts(app)
        # FAST: the answer beats the ack's hold, so there is exactly one
        # line and it is the answer. The armed ack was dropped, not lost.
        assert texts == ["Anthropic leads on long context; OpenAI on "
                         "tooling."], texts
        assert ACK not in texts, texts
        # and the line he already has is NOT closed with a state word: the
        # answer below it is what resolves it, and "<line> - done." on top of
        # the answer is the second state word main ruled out on 12-13. This
        # assertion used to REQUIRE that edit, which pinned the older rule and
        # made the gate red against the behaviour that shipped (12-16). A run
        # that leaves no answer still closes the line, and
        # test_fixes.test_a_researching_line_does_not_outlive_the_run pins that.
        assert not [e for e in _edits(app)
                    if e.rstrip().endswith("- done.")], _edits(app)
        assert app.store.task_get(1)["delivered"] == 1
    finally:
        srv.stop()


def test_the_result_arrives_even_with_no_delivery_loop(tmp_path):
    """The shape the acceptance run caught: the worker runs, the result is
    stored, and nothing drains the queue. A stored result is not a state he
    can be left in."""
    script = {"front": _quiet_front(),
              "worker": [{"content": "Anthropic, OpenAI and Google lead."
                                     "\nSTATUS: DONE"}]}
    app, srv = make_app(tmp_path, script)
    try:
        _drive(app, ASK, delivery=False)
        texts = _texts(app)
        # FAST, and with nothing draining the queue: the result still
        # reaches him, as one line
        assert texts == ["Anthropic, OpenAI and Google lead."], texts
        assert app.store.task_get(1)["delivered"] == 1
    finally:
        srv.stop()


# ---------- 2. a delegated ask that fails ----------

def test_a_delegated_ask_that_fails_says_what_went_wrong(tmp_path):
    """He asked for a pdf; the run answered in text and never built one. He
    gets the plain reason and what to do about it."""
    ask = "compare obsidian and notion, pdf please"
    script = {"front": _quiet_front(),
              "worker": [{"content": "Obsidian wins for local files.\n"
                                     "STATUS: DONE"},
                         {"content": "Obsidian wins for local files.\n"
                                     "STATUS: DONE"}]}
    app, srv = make_app(tmp_path, script)
    try:
        _drive(app, ask)
        texts = _texts(app)
        # FAST: the failure line is the one line, and there is no ack line
        # to close with a state word - the answer IS what resolves it
        assert texts == [("That one failed: no pdf was produced. Say the "
                          "word and I'll try it again.")], texts
        assert not [e for e in _edits(app) if e.rstrip().endswith(
            "- stopped.")], _edits(app)
        assert app.store.task_get(1)["delivered"] == 1
    finally:
        srv.stop()


# ---------- 3. a worker that dies, and one that answers with nothing ------

def test_a_worker_that_dies_still_tells_him(tmp_path):
    script = {"front": _quiet_front(), "worker": []}
    app, srv = make_app(tmp_path, script)

    async def boom(*a, **k):
        raise RuntimeError("kaboom")
    app._worker_run = boom
    try:
        _drive(app, ASK)
        texts = _texts(app)
        # FAST: the failure line is the only line
        assert texts == [(
            '"Best llm apis and compare them" stopped before it could '
            'answer: it stopped on an error (kaboom). Say retry and '
            "I'll run it again.")], texts
        # THE WORKER'S OWN WORDS, NOT THE TYPE (main 12-16, 7f2a4937): the
        # class name is for the log, and a man reading "an error
        # (RuntimeError)" is reading a crash. The exception's message is what
        # the worker actually said, so that is what the line carries; the type
        # stays in the trace. This test pinned the type name, which is the
        # shape the change deliberately removed.
        assert texts[-1] == (
            '"Best llm apis and compare them" stopped before it could '
            'answer: it stopped on an error (kaboom). Say retry and '
            "I'll run it again.")
        assert "RuntimeError" not in texts[-1]
        assert app.store.task_get(1)["delivered"] == 1
    finally:
        srv.stop()


def test_a_worker_that_answers_with_nothing_still_tells_him(tmp_path):
    script = {"front": _quiet_front(),
              "worker": [{"content": "STATUS: DONE"} for _ in range(6)]}
    app, srv = make_app(tmp_path, script)
    try:
        _drive(app, ASK)
        texts = _texts(app)
        # FAST: one line, and it is the plain reason
        assert texts == [("Couldn't finish: the work came back with no "
                          "answer and no file. Say the word and I'll try "
                          "another way.")], texts
        assert app.store.task_get(1)["delivered"] == 1
    finally:
        srv.stop()


# ---------- 4. a restart between the ack and the result ----------

def test_ack_and_result_survive_a_restart(tmp_path):
    from stick.agent import Stick
    from stick.llm import LLM
    from stick.store import Store

    script = {"front": _quiet_front(), "worker": []}
    app, srv = make_app(tmp_path, script)
    try:
        # the first process: he is acked, the worker finishes, the process
        # dies before the result is delivered
        async def first():
            tid = app.store.task_create("Best llm apis", ASK, origin_msg=1)
            assert await app._ack_task(tid, 1, ASK)
            app.store.task_finish(tid, "done",
                                  "Anthropic leads on long context.", [])
            return tid
        tid = run(first())
        assert _texts(app) == [ACK]

        # the next process on the same data directory
        app2 = Stick(app.cfg, Store(app.cfg.data_dir), LLM(app.cfg), app.tg)

        async def second():
            await app2._boot_recovery()
            await asyncio.sleep(0.3)
        run(second())

        texts = _texts(app)
        # the ack is not repeated, and the stored result reaches him
        assert texts.count(ACK) == 1
        assert texts[-1] == "Anthropic leads on long context."
        assert app.store.task_get(tid)["delivered"] == 1
    finally:
        srv.stop()


# ---------- 5. a burst whose second fragment is delegated ----------

def test_a_delegated_middle_of_a_thought_still_acks_and_answers(tmp_path):
    """Two model calls, one reply, was the shape: the opener was answered
    alone and the fragment it introduced was delegated into silence."""
    script = {"front": [{"content": "Comparing what?"}],
              "worker": [{"content": "A three-line comparison.\n"
                                     "STATUS: DONE"}]}
    app, srv = make_app(tmp_path, script)

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "i want a comparison of llms",
                              "message_id": 1})
            await asyncio.sleep(0.2)
            await app.handle({"text": "compare the top three llms",
                              "message_id": 2})
            await _await_finished(app)
            await asyncio.sleep(0.4)
        finally:
            delivery.cancel()

    try:
        run(asyncio.wait_for(go(), timeout=90))
        texts = _texts(app)
        # the opener is answered, then the delegated fragment is answered:
        # FAST, so the fragment's armed ack was dropped and no line of ours
        # stands between the question and the answer
        assert texts == ["Comparing what?", "A three-line comparison."], texts
    finally:
        srv.stop()


# ---------- 6. the ack itself ----------

def test_the_ack_names_the_work_and_never_echoes_his_sentence():
    from stick.agent import _ack_line

    assert _ack_line(ASK) == ACK
    assert _ack_line("compare obsidian and notion, pdf please") == (
        "Comparing that now.")
    assert _ack_line("find me a cheap flight to delhi") == (
        "Finding that now.")
    for ask in (ASK, "compare obsidian and notion, pdf please",
                "find me a cheap flight to delhi"):
        line = _ack_line(ask)
        # nothing in it is his sentence, and it is never a bare "on it"
        assert ask.lower() not in line.lower()
        assert line.strip().lower() != "on it"

# ---------- 7. the sweep itself, on a row nobody delivered ----------

def test_the_sweep_delivers_an_aged_undelivered_row(tmp_path):
    """The safety net has to work on the rows it reads: a done task whose
    result never went out is delivered by the sweep, not skipped because a
    column it reads is missing from the row."""
    import time as _t

    script = {"front": _quiet_front(), "worker": []}
    app, srv = make_app(tmp_path, script)

    async def go():
        tid = app.store.task_create("Best llm apis", ASK, origin_msg=7)
        app.store.task_mark_acked(tid)
        app.store.task_finish(tid, "done", "Anthropic leads on long "
                                           "context.", [])
        # age the row past the grace the loop gets first
        app.store.db.execute("UPDATE tasks SET finished=? WHERE id=?",
                             (_t.time() - 600, tid))
        app.store.db.commit()
        await app._delivery_sweep()
        return tid

    try:
        tid = run(go())
        assert _texts(app) == ["Anthropic leads on long context."], app.tg.sent
        assert app.store.task_get(tid)["delivered"] == 1
        assert app.store.kv_get(f"delivery_sending:{tid}") is None
    finally:
        srv.stop()


def test_a_result_whose_delivery_raised_is_never_spoken_twice(tmp_path):
    """THE PASS THAT SPOKE AND NEVER CAME BACK (12-17).

    _deliver sends the text and then the files. A raise in the second half
    leaves the words out and the row still undelivered, so the next 20s pass
    read the same row and said the same result again - a duplicate to a real
    person with no crash in the process, only an exception in one half of one
    delivery. The row is claimed before _deliver speaks, and a claim left by
    a pass that never came back closes the row instead of re-spoken it.
    """
    import time as _t

    script = {"front": _quiet_front(), "worker": []}
    app, srv = make_app(tmp_path, script)

    async def go():
        tid = app.store.task_create("Best llm apis", ASK, origin_msg=7)
        app.store.task_mark_acked(tid)
        app.store.task_finish(tid, "done", "Anthropic leads on long "
                                           "context.", [])
        app.store.db.execute("UPDATE tasks SET finished=? WHERE id=?",
                             (_t.time() - 600, tid))
        app.store.db.commit()
        real_deliver = app._deliver

        async def deliver_then_die(res):
            # the line really goes, and then the record of it does not:
            # the row is left exactly as a death after the send leaves it
            await real_deliver(res)
            app.store.db.execute("UPDATE tasks SET delivered=0 WHERE id=?",
                                 (tid,))
            app.store.db.commit()
            raise RuntimeError("the pass died after the line went")

        app._deliver = deliver_then_die
        await app._delivery_sweep()
        app._deliver = real_deliver
        await app._delivery_sweep()
        return tid

    try:
        tid = run(go())
        assert _texts(app) == ["Anthropic leads on long context."], app.tg.sent
        # closed, not left for a third pass to speak again
        assert app.store.task_get(tid)["delivered"] == 1
        # and the ledger says the one true thing about it: it may have landed
        states = [r["state"] for r in app.store.delivery_rows()]
        assert states == ["unconfirmed"], states
        # the claim is removed, not left behind as a blank row per task
        assert app.store.kv_get(f"delivery_sending:{tid}") is None
    finally:
        srv.stop()


def test_deliveries_names_an_unconfirmed_row_and_its_reason(tmp_path):
    """THE ROW THAT SAYS "unconfirmed" AND NOTHING ELSE (12-17).

    /deliveries is where he looks when something may not have arrived. The
    label map only named sent, pending and dead, so an unconfirmed row fell
    through to the raw state, and the reason was gated on state == "dead":
    the doubt was visible and its sentence was not. The reason is the whole
    point - it says whether asking for the message again is worth it."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app.tg = T.Telegram(token="t", allowed_users=[1], store=app.store)
    said = []

    async def say(text, **kw):
        said.append(str(text))
        return 1
    app._say = say
    try:
        did = app.store.delivery_add("telegram", "task",
                                      "Anthropic leads on long context.")
        app.store.delivery_unconfirmed(
            did, "the pass that spoke for it did not come back")
        asyncio.run(app._command("/deliveries", {"message_id": 1}))
        assert "unconfirmed" in said[-1].lower(), said[-1]
        assert "did not come back" in said[-1], said[-1]
    finally:
        srv.stop()


def test_a_cancelled_worker_still_ends_in_a_line(tmp_path):
    """A worker torn down mid-run used to leave the ack as the last word."""
    script = {"front": _quiet_front(), "worker": []}
    app, srv = make_app(tmp_path, script)

    async def hang(*a, **k):
        await asyncio.sleep(30)
    app._worker_run = hang

    async def go():
        await app.handle({"text": ASK, "message_id": 1})
        for _ in range(100):
            if app.workers:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.3)      # the worker is inside its run
        for w in list(app.workers.values()):
            w.cancel()
        await asyncio.sleep(0.6)
        # the sweep gives a fresh row 30s before it speaks for it
        app.store.db.execute("UPDATE tasks SET created=created-600")
        app.store.db.commit()
        await app._delivery_sweep()

    try:
        run(asyncio.wait_for(go(), timeout=60))
        texts = _texts(app)
        # FAST: the sweep speaks once, and the line is the reason
        assert texts == [(
            '"Best llm apis and compare them" stopped before it could '
            'answer: it was stopped before it answered. Say retry and '
            "I'll run it again.")], app.tg.sent
    finally:
        srv.stop()


def test_the_ack_names_the_work_from_the_title_when_his_ask_does_not():
    from stick.agent import _ack_line

    # a follow-up names no action: the task's own title says what it is
    assert _ack_line("u know what to do", "Gist of the video") == (
        "Working on gist of the video now.")
    # a verb in his ask still wins
    assert _ack_line(ASK, "Best llm apis") == ACK
    # the generic line is the last resort, when there is no name at all
    assert _ack_line("", "") == "Looking at that now."

def test_a_worker_that_raises_with_no_message_never_invents_a_cause(tmp_path):
    """A failure line may only use a reason the worker gave. The old
    composer appended "That job needs a login I do not have" to any reply
    that mentioned being blocked, which the worker never said."""
    script = {"front": _quiet_front(), "worker": []}
    app, srv = make_app(tmp_path, script)

    async def boom(*a, **k):
        raise RuntimeError("")
    app._worker_run = boom
    try:
        _drive(app, ASK)
        texts = _texts(app)
        assert len(texts) == 1, texts
        assert "login" not in texts[-1].lower(), texts[-1]
        # a type with nothing to say behind it gets a plain sentence, never
        # its own name (7f2a4937): "an error (RuntimeError)" is the crash the
        # line exists to keep off his screen, and it invents no cause either
        assert texts[-1] == (
            '"Best llm apis and compare them" stopped before it could '
            "answer: it stopped on an error (it did not say why). Say retry "
            "and I'll run it again."), texts[-1]
        assert "RuntimeError" not in texts[-1]
    finally:
        srv.stop()


def test_a_slow_task_acks_then_answers_and_never_acks_after(tmp_path):
    """THE OTHER HALF OF THE PROMISE (main 12-17).

    The eight tests above are all fast tasks: the answer beats the armed ack
    and the line he gets is the answer. This is the case they no longer cover,
    and the one the drop exists to protect: when the work takes longer than the
    ack's hold, the ack goes out first, the answer follows, and the ack never
    arrives after an answer he has already read.

    The hold is cfg.ack_delay_s, so this sets it short and makes the worker
    slower than it, rather than sleeping four seconds in the suite.
    """
    script = {"front": _quiet_front(),
              "worker": [{"content": "Slow answer.\nSTATUS: DONE"}]}
    app, srv = make_app(tmp_path, script)
    app.cfg.ack_delay_s = 0.2
    real = type(app)._worker_run

    async def slow(*a, **k):
        await asyncio.sleep(1.0)      # past the ack's hold, not past the test
        return await real(app, *a, **k)

    app._worker_run = slow
    try:
        _drive(app, ASK)
        texts = _texts(app)
        assert texts[0] == ACK, texts
        assert texts[-1] == "Slow answer.", texts
        assert texts.count(ACK) == 1, texts
        # and never after the answer
        assert ACK not in texts[1:], texts
        assert app.store.task_get(1)["delivered"] == 1
    finally:
        srv.stop()


def test_a_slow_pdf_ask_acks_and_edits_that_line_to_the_pdf(tmp_path,
                                                            monkeypatch):
    """A PDF ASK IS NOT A REASON TO GO SILENT, and its line is the one edited.

    A pdf ask produces nothing until the document exists, so it is slower than
    most and needs the start line most. Driven through the real front door
    with the worker held past the ack's hold: the ack goes out first, that
    same message is then EDITED to "Writing the PDF now", and the answer and
    the document follow. That edit is the pdf milestone landing on the line he
    already has - the path the line-closing fix depends on, and the one the
    fast pdf drive in test_fixes cannot reach because there is no line there.

    The worker is held well past the hold on purpose: at 1.0s the pdf retry
    path can finish the task before the ack fires, and the drive then measures
    nothing (the ack is dropped, correctly, for a task that answered).
    """
    script = {"front": _quiet_front(),
              "worker": [
                  {"tool_calls": [("web_search", {"query": "phone prices"})]},
                  {"tool_calls": [("pdf", {"kind": "prose", "title": "Prices",
                                           "body": "x" * 200,
                                           "filename": "prices.pdf"})]},
                  {"tool_calls": [("file_done", {"path": "out/prices.pdf"})]},
                  {"content": "Plain answer: made the pdf."}]}
    # THE SEARCH ANSWERS FROM HERE, NOT FROM THE NETWORK (12-19). The script
    # calls web_search, and the real one went out to the search engines: on a
    # box that cannot reach them the call failed, the run ended partial on a
    # failed tool, and the milestone line was closed "- stopped." - a test of
    # the ack and the pdf edit measuring the host's network instead.
    from stick import tools as _tools
    monkeypatch.setitem(_tools._IMPLS, "web_search",
                        lambda a, c, ap: "1. Phone A - 20,000 - https://a.test")
    app, srv = make_app(tmp_path, script)
    app.cfg.ack_delay_s = 0.2
    real = type(app)._worker_run

    async def slow(*a, **k):
        await asyncio.sleep(2.0)      # past the hold, and past the retry
        return await real(app, *a, **k)

    app._worker_run = slow
    try:
        _drive(app, "compare phone prices and save it as a pdf")
        texts = [str(t) for t in _texts(app)]
        edits = [str(e) for e in _edits(app)]
        # the ack went out first, in our words, and it is the promise
        assert texts[0] == "Comparing that now.", texts
        # the pdf milestone is an EDIT of that message, never a second text
        assert edits == ["Writing the PDF now"], (texts, edits)
        assert not any("writing the pdf" in t.lower() for t in texts), texts
        # and the answer and the document follow
        assert texts[-1] == "Plain answer: made the pdf.", texts
        assert "doc" in [k for k, b in app.tg.sent], app.tg.sent
        # the record points at the ack's own message, which is why the edit
        # and the close land on the line he is holding
        rec = app.store.kv_get("milestone_rec:1") or ""
        assert '"mid": "1"' in rec, rec
    finally:
        srv.stop()


def test_a_task_that_outlasts_the_grace_still_gets_its_ack(tmp_path):
    """THE GRACE, NOT THE HOLD (gate 7, main 12-17).

    The slow test above pins cfg.ack_delay_s: it sets the hold short and makes
    the worker slower than it. This pins the OTHER timer - _ACK_FLUSH_GRACE_S
    (1.5s), which re-arms the line at turn end so a task that outlasts the turn
    still gets its ack rather than waiting out the full armed delay. Gate 7
    showed the difference by measurement: setting the grace to 0.0 left the
    ack_delay test passing, because that test never reaches it.

    2.2s: past turn end, past the 1.5s grace, past the harness's 0.05s
    ack_delay_s - and still short enough not to slow the suite.
    """
    script = {"front": _quiet_front(),
              "worker": [{"content": "Slow answer.\nSTATUS: DONE"}]}
    app, srv = make_app(tmp_path, script)
    real = type(app)._worker_run

    async def slow(*a, **k):
        await asyncio.sleep(2.2)
        return await real(app, *a, **k)

    app._worker_run = slow
    try:
        _drive(app, ASK)
        texts = _texts(app)
        assert texts == [ACK, "Slow answer."], texts
        assert app.store.task_get(1)["delivered"] == 1
    finally:
        srv.stop()


def test_the_fragment_flow_gets_its_ack_when_the_work_outlasts_the_grace(
        tmp_path):
    """THE SAME GRACE, IN THE TWO-MESSAGE FLOW (gate 7, main 12-17).

    The opener is answered by the front lane and the fragment it introduces is
    delegated. When that work outlasts the grace, the fragment's ack must go
    out before the answer - and exactly once. Gate 7 had not driven this shape
    and nothing pinned it.
    """
    script = {"front": [{"content": "Comparing what?"}],
              "worker": [{"content": "A three-line comparison.\n"
                                     "STATUS: DONE"}]}
    app, srv = make_app(tmp_path, script)
    real = type(app)._worker_run

    async def slow(*a, **k):
        await asyncio.sleep(2.2)
        return await real(app, *a, **k)

    app._worker_run = slow

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "i want a comparison of llms",
                              "message_id": 1})
            await asyncio.sleep(0.2)
            await app.handle({"text": "compare the top three llms",
                              "message_id": 2})
            await _await_finished(app)
            await asyncio.sleep(0.6)
        finally:
            delivery.cancel()

    try:
        run(asyncio.wait_for(go(), timeout=90))
        texts = _texts(app)
        assert texts[0] == "Comparing what?", texts
        assert texts[-1] == "A three-line comparison.", texts
        assert texts.count(
            "Comparing that now."
        ) == 1, texts
        assert texts.index(
            "Comparing that now."
        ) < texts.index("A three-line comparison."), texts
    finally:
        srv.stop()


def test_a_task_that_answers_inside_the_grace_costs_one_message(tmp_path):
    """WHAT THE GRACE IS FOR (gate 7, main 12-17).

    The grace (1.5s after turn end) re-arms the line so a task that outlasts
    the turn still gets its ack - but a task that answers INSIDE the grace must
    still cost one message, because the answer beats the re-armed line and the
    line is dropped.

    This is the case that tells the two timers apart. With the grace set to
    0.0 the line fires the instant the turn ends, so a 0.5s worker reads an ack
    and then an answer - two messages for work that answered in half a second.
    With the grace in place, the answer wins and he reads one line.
    """
    script = {"front": _quiet_front(),
              "worker": [{"content": "Quick answer.\nSTATUS: DONE"}]}
    app, srv = make_app(tmp_path, script)
    real = type(app)._worker_run

    async def slowish(*a, **k):
        await asyncio.sleep(0.5)      # past turn end, inside the grace
        return await real(app, *a, **k)

    app._worker_run = slowish
    try:
        _drive(app, ASK)
        texts = _texts(app)
        assert texts == ["Quick answer."], texts
        assert app.store.task_get(1)["delivered"] == 1
    finally:
        srv.stop()
