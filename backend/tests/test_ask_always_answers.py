"""Every ask ends in a message to the owner, and a vague ask asks what the
thing is instead of scanning for it.

Two live defects on e5a9676, each proven with per-ask logs (REG-177,
REG-178):
- "tidy things up" and "what is taking up the most space across all my
  folders" ended with the task row parked/interrupted, delivered=0, and
  nothing in history after the user's line.
- "shift my evening thing to tomorrow evening" acked twice and went silent,
  with the row reading "#1 interrupted" while the worker kept stepping: the
  worker's own process booted the app class, whose stale sweep parks every
  running task, its own included.
- "move my thing to tomorrow" ran find /data and ls -la /data, and the
  folder ask tried list_files "/" and "/sdcard", before failing.
- "order the usual" answered with a retry offer instead of the question
  that would let it succeed.
"""

import asyncio
import json
import time

import pytest

from test_core import FakeTG, make_app, run
from solus import agent as agent_mod
from solus.agent import Solus


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _park(store, tid, status="interrupted", ago=60):
    store.db.execute(
        "UPDATE tasks SET status=?, finished=? WHERE id=?",
        (status, time.time() - ago, tid))
    store.db.commit()


# ---------------------------------------------------------------- the child

def test_a_worker_process_does_not_park_the_task_it_runs(tmp_path):
    """workerd builds the app class to run one worker loop. Its stale sweep
    marked the running task interrupted 21 s after boot while the worker
    kept stepping (live 12-10). The child never sweeps."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Tidy up", "tidy things up", origin_msg=1)
    app.store.db.execute("UPDATE tasks SET status='running' WHERE id=?",
                         (tid,))
    app.store.db.commit()
    Solus(app.cfg, app.store, app.llm, FakeTG(), worker_child=True)
    assert app.store.task_get(tid)["status"] == "running"
    srv.stop()


def test_the_app_still_sweeps_stale_running_tasks(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Tidy up", "tidy things up", origin_msg=1)
    app.store.db.execute("UPDATE tasks SET status='running' WHERE id=?",
                         (tid,))
    app.store.db.commit()
    Solus(app.cfg, app.store, app.llm, FakeTG())
    assert app.store.task_get(tid)["status"] == "interrupted"
    srv.stop()


# ------------------------------------------------------- the reply guarantee

def test_an_interrupted_task_with_no_reply_gets_one(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Storage usage across folder",
                                "what is taking up the most space",
                                origin_msg=7)
    _park(app.store, tid)
    assert run(app._silence_sweep()) == 1
    texts = _texts(app)
    assert texts, "an interrupted ask must still be answered"
    assert "interrupted" in texts[0] and "retry" in texts[0].lower()
    assert app.store.task_get(tid)["delivered"] == 1
    assert run(app._silence_sweep()) == 0, "one ask, one message"
    srv.stop()


def test_an_interrupted_task_with_a_checkpoint_is_picked_up_again(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Tidy up overview", "tidy the notes folder",
                                origin_msg=8)
    app.store.kv_set(f"task_ckpt_{tid}",
                     json.dumps([{"role": "user", "content": "x"}]))
    _park(app.store, tid)
    started = []
    app._start_worker = lambda *a, **k: started.append(a)
    run(app._silence_sweep())
    assert started and started[0][0] == tid
    assert "picked it up" in _texts(app)[0].lower()
    assert app.store.task_get(tid)["status"] == "running"
    srv.stop()


def test_a_failed_task_that_was_delivered_is_not_spoken_for_again(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Order the usual", "order the usual",
                                origin_msg=9)
    app.store.task_finish(tid, "failed", "couldn't finish", [])
    app.store.task_mark_delivered(tid)
    assert run(app._silence_sweep()) == 0
    assert not _texts(app)
    srv.stop()


def test_a_scheduled_task_with_no_origin_is_not_a_silent_ask(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Nightly check", "check the thing", None)
    _park(app.store, tid)
    assert run(app._silence_sweep()) == 0
    assert not _texts(app)
    srv.stop()


def test_a_worker_that_raises_still_answers(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})

    async def boom(*a, **k):
        raise RuntimeError("kaboom")
    app._worker_run = boom

    async def go():
        tid = app.store.task_create("Tidy up", "tidy things up",
                                    origin_msg=3)
        await app._worker(tid, "Tidy up", "tidy things up")
        res = app.results.get_nowait()
        await app._deliver(res)
        return tid

    tid = run(asyncio.wait_for(go(), 30))
    texts = _texts(app)
    assert texts, "a crashed worker must not leave the ask unanswered"
    assert "stopped before it could answer" in texts[0]
    assert app.store.task_get(tid)["delivered"] == 1
    srv.stop()


def test_a_worker_that_is_cancelled_still_answers(tmp_path):
    """A cancel writes no row by itself: the worker is gone and the row is
    left running. The sweep is what answers for it, so the reply does not
    depend on the worker finishing."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})

    async def hang(*a, **k):
        await asyncio.sleep(30)
    app._worker_run = hang

    async def go():
        tid = app.store.task_create("Storage usage", "what is taking up "
                                    "the most space", origin_msg=4)
        w = asyncio.ensure_future(app._worker(tid, "Storage usage",
                                              "what is taking up the most "
                                              "space"))
        await asyncio.sleep(0.05)
        w.cancel()
        try:
            await w
        except asyncio.CancelledError:
            pass
        return tid

    tid = run(asyncio.wait_for(go(), 30))
    assert app.store.task_get(tid)["status"] == "running"
    assert not _texts(app), "a cancel is not a message"
    # nothing is stepping the row any more: the sweep answers for it
    app.store.db.execute("UPDATE tasks SET created=? WHERE id=?",
                         (time.time() - 600, tid))
    app.store.db.commit()
    assert run(app._silence_sweep()) == 1
    assert _texts(app) and "interrupted" in _texts(app)[0]
    assert app.store.task_get(tid)["status"] == "interrupted"
    assert app.store.task_get(tid)["delivered"] == 1
    srv.stop()


def test_a_live_worker_is_never_spoken_for(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})

    async def hang(*a, **k):
        await asyncio.sleep(30)
    app._worker_run = hang

    async def go():
        tid = app.store.task_create("Storage usage", "count the files",
                                    origin_msg=6)
        app.store.db.execute("UPDATE tasks SET created=? WHERE id=?",
                             (time.time() - 600, tid))
        app.store.db.commit()
        w = asyncio.ensure_future(app._worker(tid, "Storage usage",
                                              "count the files"))
        app.workers[tid] = w
        await asyncio.sleep(0.05)
        assert await app._silence_sweep() == 0
        assert not _texts(app)
        w.cancel()
        try:
            await w
        except asyncio.CancelledError:
            pass
        return tid

    run(asyncio.wait_for(go(), 30))
    srv.stop()


def test_an_owner_stop_is_not_a_reply(tmp_path):
    """Stopping a task is the owner's own action: it needs no message."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})

    async def hang(*a, **k):
        await asyncio.sleep(30)
    app._worker_run = hang

    async def go():
        tid = app.store.task_create("Storage usage", "count the files",
                                    origin_msg=5)
        w = asyncio.ensure_future(app._worker(tid, "Storage usage",
                                              "count the files"))
        await asyncio.sleep(0.05)
        app.store.task_finish(tid, "cancelled", "stopped by owner", [])
        w.cancel()
        try:
            await w
        except asyncio.CancelledError:
            pass
        return tid

    tid = run(asyncio.wait_for(go(), 30))
    assert not _texts(app)
    assert app.store.task_get(tid)["delivered"] == 0
    srv.stop()


# ------------------------------------------------------------- vague asks

VAGUE = [
    ("move my thing to tomorrow", "What is it you want moved to tomorrow"),
    ("shift my evening thing to tomorrow evening",
     "What is it you want moved to tomorrow evening"),
    ("tidy things up", "Which folder or area should I tidy"),
    ("order the usual", "What's the usual"),
]


@pytest.mark.parametrize("ask,question", VAGUE)
def test_a_vague_ask_asks_what_the_thing_is(tmp_path, ask, question):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}],
                                   "worker": []})
    run(asyncio.wait_for(app.handle({"text": ask, "message_id": 5}), 30))
    texts = _texts(app)
    assert texts and texts[0].startswith(question), texts
    assert app.store.tasks() == [], "no task, so nothing can scan for it"
    assert srv.requests == [], "the model is not asked to guess either"
    srv.stop()


def test_a_named_object_is_not_a_missing_referent():
    from solus.agent import _missing_referent
    for ask in ("move the flight report to tomorrow",
                "delete the build folder to free up space",
                "scan my home folder for any notes.txt files",
                "clear out my working folder completely so I start fresh",
                "look in my reports folder for pdfs",
                "write today's date into notes.txt in my working folder",
                "how many files are on this device altogether",
                "remind me friday 8am to check the challan"):
        assert _missing_referent(ask) is None, ask
    for ask in ("move my thing to tomorrow", "tidy things up",
                "order the usual", "shift my evening thing"):
        assert _missing_referent(ask), ask


def test_a_named_object_anywhere_beats_the_vague_word():
    """The vague word is the referent only when the ask names nothing else
    besides the verb and a time word. A noun anywhere in it is what the ask
    is about, so it searches rather than asking (live 12-10, B-51)."""
    from solus.agent import _missing_referent
    for ask in ("find the solus agent android thing",
                "find my stuff in the garage",
                "order the usual coffee beans",
                "tidy things up in downloads"):
        assert _missing_referent(ask) is None, ask
    for ask in ("move my thing to tomorrow", "shift my evening thing",
                "tidy things up", "order the usual",
                "delete the other one", "move that one to friday"):
        assert _missing_referent(ask), ask


def test_the_delegate_tool_refuses_a_vague_ask(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    app._current_msg_id = 9
    tok = agent_mod._TURN_TEXT.set("order the usual")
    try:
        out = run(app._front_tool({"function": {
            "name": "delegate_task",
            "arguments": json.dumps({"title": "Order the usual",
                                     "brief": "order the usual"})}}))
    finally:
        agent_mod._TURN_TEXT.reset(tok)
    assert "asked what it is" in out
    assert app.store.tasks() == []
    assert _texts(app) and "What's the usual" in _texts(app)[0]
    srv.stop()


def test_a_worker_started_on_a_vague_ask_asks_instead_of_scanning(tmp_path):
    """Backstop: a task created by a path the front gate does not cover
    still asks, and never reaches a tool."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    ran = []
    from solus import tools as T
    saved = dict(T._IMPLS)

    def spy(name, *a, **k):
        ran.append(name)
        raise AssertionError("no tool may run for a vague ask")
    T._IMPLS["shell"] = spy
    T._IMPLS["list_files"] = spy
    try:
        async def go():
            tid = app.store.task_create("Tidy up overview", "tidy things up",
                                        origin_msg=11)
            app.store.kv_set("origin_text",
                             json.dumps({str(tid): "tidy things up"}))
            await app._worker_run(tid, "Tidy up overview", "tidy things up")
            return tid
        tid = run(asyncio.wait_for(go(), 30))
    finally:
        T._IMPLS.clear()
        T._IMPLS.update(saved)
    assert ran == []
    row = app.store.task_get(tid)
    assert row["status"] == "failed"
    res = app.results.get_nowait()
    assert "Which folder or area should I tidy" in res["text"]
    assert srv.requests == []
    srv.stop()


def test_a_missing_referent_failure_asks_for_the_referent(tmp_path):
    """The retry-shaped non-answer: "I do not know what \"the usual\"
    refers to ... say the word and I'll try it again" is an offer to repeat
    the failure. The reply is the question that asks for the referent."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Order the usual", "order the usual",
                                origin_msg=12)
    app.store.kv_set("origin_text", json.dumps({str(tid): "order the usual"}))
    shrug = ('That one failed: I do not know what "the usual" refers to, as '
             'no context or list of usual items was provided. Say the word '
             "and I'll try it again.")
    app.store.task_finish(tid, "failed", shrug, [])
    run(app._deliver({"task_id": tid, "ok": False, "text": shrug,
                      "files": []}))
    texts = _texts(app)
    assert texts, texts
    assert texts[0].startswith('What do you mean by "the usual"?'), texts
    assert "try it again" not in texts[0].lower()
    assert app.store.task_get(tid)["delivered"] == 1
    srv.stop()


def test_a_plain_failure_keeps_its_retry_offer(tmp_path):
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    tid = app.store.task_create("Build the report", "build the report",
                                origin_msg=13)
    app.store.task_finish(tid, "failed", "the renderer crashed", [])
    run(app._deliver({"task_id": tid, "ok": False,
                      "text": "the renderer crashed", "files": []}))
    texts = _texts(app)
    assert texts and "try it again" in texts[0].lower(), texts
    srv.stop()


def test_the_question_names_the_ask_it_belongs_to():
    from solus.agent import _referent_question
    assert _referent_question("order the usual").startswith("What's the usual")
    assert "moved to tomorrow" in _referent_question("move my thing to tomorrow")
    assert "tidy" in _referent_question("tidy things up")
