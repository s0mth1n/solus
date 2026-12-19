"""A repeated ask is answered "Already did that one" only when the first
answer reached him (BUGS B17, 12-19).

B17 on the phone: repeating a prompt got "Already did that one. Want a fresh
one?" and no tools ran. The dedupe itself is deliberate - an identical ask
inside DONE_DEDUPE_S of a finished task is a double send - and its guards
were checked edge by edge here with the fakes: a failed task, an ask that
acts on the world, and an ask after the window all run again, and a repeat
of an answer he did see is still caught.

One edge was wrong. _result_surfaced is the guard that says "a finished task
only blocks a repeat when its answer really reached the owner", and it read
only the result text. Measured on f730a30: the task finished with a real
answer, the send of that answer failed (tasks.delivered stayed 0), he asked
again, and he was told "Already did that one" about an answer he never got.
The row already records whether the answer reached him; the guard now reads
it.
"""
import asyncio
import json
import time

from test_core import make_app, run

ASK = "look up who founded the Pallava dynasty and when they ruled"
ANSWER = ("The Pallavas ruled Kanchipuram from the 3rd to the 9th century; "
          "Mahendravarman I built rock temples.")
DUP = "Already did that one"


def _deleg():
    return {"tool_calls": [("delegate_task", {
        "title": "Pallava dynasty history", "brief": ASK})]}


def _app(tmp_path):
    app, srv = make_app(tmp_path, {
        "front": [_deleg(), {"content": "On it."}] * 2,
        "worker": [{"content": ANSWER}] * 2,
        "memory": [{"content": "NOTHING"}] * 6,
        "quick": [{"content": "ok"}] * 6})
    app.cfg.quiet_start = app.cfg.quiet_end = 0
    return app, srv


def _drive(app, first_send_fails: bool):
    sent, fail = [], {"on": first_send_fails}
    orig = app.tg.send

    async def send(t, reply_to=None, buttons=None):
        if fail["on"] and "Pallavas ruled" in t:
            raise RuntimeError("network down")
        sent.append(t)
        return await orig(t, reply_to=reply_to, buttons=buttons)
    app.tg.send = send

    async def go():
        d = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": ASK, "message_id": 10})
            for _ in range(200):
                t = app.store.tasks()
                if t and t[0]["status"] != "running":
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(1.0)
            fail["on"] = False
            await app.handle({"text": ASK, "message_id": 11})
            for _ in range(200):
                if len(app.store.tasks()) > 1 and all(
                        r["status"] != "running" for r in app.store.tasks()):
                    break
                if any(DUP in s for s in sent):
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(1.0)
        finally:
            d.cancel()
    run(asyncio.wait_for(go(), 60))
    return sent


def test_a_repeat_of_an_answer_he_never_got_runs_again(tmp_path):
    app, srv = _app(tmp_path)
    sent = _drive(app, first_send_fails=True)
    first = app.store.db.execute(
        "SELECT status, delivered FROM tasks ORDER BY id LIMIT 1").fetchone()
    assert (first["status"], first["delivered"]) == ("done", 0), dict(first)
    assert not any(DUP in s for s in sent), sent
    assert any("Pallavas ruled" in s for s in sent), sent
    srv.stop()


def test_a_repeat_of_an_answer_he_saw_is_still_caught(tmp_path):
    """The dedupe is kept: the answer reached him, he sent the same ask
    again inside the window, and no second task runs."""
    app, srv = _app(tmp_path)
    sent = _drive(app, first_send_fails=False)
    assert sum("Pallavas ruled" in s for s in sent) == 1, sent
    assert any(DUP in s for s in sent), sent
    assert len(app.store.tasks()) == 1, app.store.tasks()
    srv.stop()


# ---- the other edges, pinned at _pre_dup so each guard is named ----

def _done(app, text, ago=30, status="done", delivered=1,
          result="The Pallavas ruled Kanchipuram for six centuries."):
    tid = app.store.task_create("Pallava dynasty history", text,
                                origin_msg=5)
    app.store.task_finish(tid, status, result, [])
    app.store.db.execute("UPDATE tasks SET finished=?, delivered=? "
                         "WHERE id=?", (time.time() - ago, delivered, tid))
    app.store.db.commit()
    app.store.kv_set("origin_text", json.dumps({str(tid): text}))
    return tid


def test_the_dedupe_guards_hold_edge_by_edge(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    _done(app, ASK)
    assert app._pre_dup(ASK, 99) is not None          # seen, in the window
    srv.stop()

    for kw in ({"ago": 200},                  # after DONE_DEDUPE_S
               {"status": "failed"},          # the earlier run failed
               {"delivered": 0},              # the answer never reached him
               {"result": "Couldn't finish that one."}):  # a failure said
        app, srv = make_app(tmp_path / str(len(kw)) / next(iter(kw)),
                            {"front": [], "worker": []})
        _done(app, ASK, **kw)
        assert app._pre_dup(ASK, 99) is None, kw
        srv.stop()

    # an ask that acts on the world means do it again
    app, srv = make_app(tmp_path / "world", {"front": [], "worker": []})
    act = "send a text to +919000000001 saying the pallava note is ready"
    _done(app, act)
    assert app._pre_dup(act, 99) is None
    srv.stop()
