"""A silent steer judge must not swallow the ask.

The shape (main 12-17): three asks arrive while work is running. The steer
judge is a light-model call, and when it answers nothing the code used to take
the ask as an AMEND to the running task - the 12-15 trade, where a wrong AMEND
costs a note and a wrong NEW costs a duplicate job. What that cost in practice:
the ask was noted on another task, acknowledged with a reaction, and never
became a task or got a line of its own. A duplicate he can see and cancel; a
vanished ask he cannot even find.

Narrowed, not overturned: the retry with room stays (that is what 12-15 added),
and a judge that says AMEND with content still amends.

What the last assertion counts moved on 12-19 and the defect did not: the ack
used to end "I'll send you the result when it's done", and that promise was
taken out by the owner's ruling (29019ba5). A line per ask is still the pin.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app  # noqa: E402


def run(c):
    return asyncio.run(c)


def test_a_silent_judge_does_not_swallow_a_new_ask(tmp_path, monkeypatch):
    """The trace this comes from: two asks fast-delegated in code, the third
    reaching a judge that answers nothing. Three asks in, three tasks and three
    lines out - and the third is not answered with a reaction alone."""
    import solus.agent as A
    monkeypatch.setattr(A, "_PROGRESS_RECEIPT_S", 0.5)
    asks = ["compare three free LLM tiers and pick one",
            "write me a shopping list file for the weekend",
            "summarise the notes I sent into three lines"]
    # the script that produced the defect: two front steps per ask, so the
    # fast-delegated asks drift it out of step and the third ask's judge call
    # is answered with an empty step
    front = []
    for i in range(3):
        front.append({"tool_calls": [("delegate_task",
                      {"title": f"task {i}", "brief": f"do job {i}"})]})
        front.append({"content": ""})
    worker = []
    for i in range(3):
        for _ in range(3):
            worker.append({"delay": 1.2,
                           "content": f"job {i} done. STATUS: DONE"})
    app, srv = make_app(tmp_path, {"front": front, "worker": worker})

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            for i, a in enumerate(asks):
                await app.handle({"text": a, "message_id": i + 1})
                await asyncio.sleep(0.05)
            for _ in range(400):
                rows = app.store.tasks()
                if len(rows) >= 3 and all(r["status"] in ("done", "failed")
                                          for r in rows):
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(1.0)
        finally:
            delivery.cancel()
    run(asyncio.wait_for(go(), timeout=90))
    try:
        rows = list(app.store.db.execute(
            "SELECT id, origin_msg FROM tasks ORDER BY id"))
        origins = [r[1] for r in rows]
        assert sorted(origins) == [1, 2, 3], (
            "an ask never became a task: %r" % (origins,))
        lines = [str(b) for k, b in app.tg.sent if k == "text"]
        # ONE LINE PER ASK, IN TODAY'S WORDS (12-19). This counted texts
        # holding "send you the result" until 12-19 01:59, when the owner's
        # ruling took that promise out of the ack (29019ba5): it promised a
        # result before anything was tried, so a turn that ended in a refusal
        # had broken it in the same breath. What the defect was about is
        # unchanged - every ask gets a line of its own - so the line is
        # computed from the function the product sends with, and the wording
        # can move again without the defect coming back unseen.
        acks = [A._ack_line(a) for a in asks]
        assert len(set(acks)) == 3, acks
        for ack in acks:
            assert lines.count(ack) == 1, (ack, lines)
    finally:
        srv.stop()


def test_a_judge_that_says_amend_still_amends(tmp_path):
    """The 12-15 trade is narrowed, not overturned: content still decides."""
    app, srv = make_app(tmp_path, [{"content": "AMEND"}])
    tid = app.store.task_create("PDF comparing Restic and Borg", "brief")
    task = app.store.task_get(tid)
    try:
        assert run(app._is_steer("put the table before the summary",
                                 task)) is True
    finally:
        srv.stop()
