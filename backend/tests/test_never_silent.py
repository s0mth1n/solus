"""A delegated ask always answers.

The loop he actually experiences: he asks for work, one short line tells him
it started, and a result or a plain failure line ends it. Silence is never an
outcome, and the line he gets at the start is our words for the work, never
his own sentence handed back to him (main 12-16).

Every test here drives the real front door (`app.handle`) with a scripted
model and a fake Telegram, the way the app's other behaviour tests do, and
pins the exact text he receives.
"""

import asyncio

import pytest

from test_core import make_app, run
from solus import telegram as T

ASK = "research the best llm apis and compare them"
ACK = "Researching that now. I'll send you the result when it's done."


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
        # the ack is our words for the work: not his sentence handed back,
        # and never a bare "on it"
        assert texts[0] == ACK
        assert ASK not in texts[0]
        # the result is the worker's answer, as it stands
        assert texts[-1] == "Anthropic leads on long context; OpenAI on " \
                            "tooling."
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
        assert texts[0] == ACK
        assert texts[-1] == "Anthropic, OpenAI and Google lead."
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
        assert texts[0] == (
            "Comparing that now. I'll send you the result when it's done.")
        assert texts[-1] == ("That one failed: no pdf was produced. Say the "
                             "word and I'll try it again.")
        assert _edits(app)[-1] == "Comparing that now - stopped."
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
        assert texts[0] == ACK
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
        assert texts[0] == ACK
        assert texts[-1] == ("Couldn't finish: the work came back with no "
                             "answer and no file. Say the word and I'll try "
                             "another way.")
        assert app.store.task_get(1)["delivered"] == 1
    finally:
        srv.stop()


# ---------- 4. a restart between the ack and the result ----------

def test_ack_and_result_survive_a_restart(tmp_path):
    from solus.agent import Solus
    from solus.llm import LLM
    from solus.store import Store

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
        app2 = Solus(app.cfg, Store(app.cfg.data_dir), LLM(app.cfg), app.tg)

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
        assert "Comparing what?" in texts
        # the delegated fragment is acked in our words and answered
        assert texts[1] == (
            "Comparing that now. I'll send you the result when it's done.")
        assert texts[-1] == "A three-line comparison."
    finally:
        srv.stop()


# ---------- 6. the ack itself ----------

def test_the_ack_names_the_work_and_never_echoes_his_sentence():
    from solus.agent import _ack_line

    assert _ack_line(ASK) == ACK
    assert _ack_line("compare obsidian and notion, pdf please") == (
        "Comparing that now. I'll send you the result when it's done.")
    assert _ack_line("find me a cheap flight to delhi") == (
        "Finding that now. I'll send you the result when it's done.")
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
        assert texts[0] == ACK
        assert texts[-1] == (
            '"Best llm apis and compare them" stopped before it could '
            "answer: it was stopped before it answered. Say retry and "
            "I'll run it again."), app.tg.sent
    finally:
        srv.stop()


def test_the_ack_names_the_work_from_the_title_when_his_ask_does_not():
    from solus.agent import _ack_line

    # a follow-up names no action: the task's own title says what it is
    assert _ack_line("u know what to do", "Gist of the video") == (
        "Working on gist of the video now. I'll send you the result when "
        "it's done.")
    # a verb in his ask still wins
    assert _ack_line(ASK, "Best llm apis") == ACK
    # the generic line is the last resort, when there is no name at all
    assert _ack_line("", "") == (
        "Working on that now. I'll send you the result when it's done.")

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
        assert texts[0] == ACK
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
