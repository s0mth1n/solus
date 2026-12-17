"""The answer path claims before it speaks, so a dead pass is not said twice.

The delivery sweep writes `delivery_sending:{id}` before it speaks and closes a
row whose claim outlived its pass as unconfirmed. The delivery LOOP did not:
its pass called _deliver straight from the queue, so a process that died
between the transport accepting the answer and `delivered` landing left a row
that looked untouched, and the next boot said the same answer again.

The claim belongs where the line leaves, not where the sweep starts. These two
tests are the two halves of that: the answer path must claim before it speaks,
and a claimed row must be closed unconfirmed rather than spoken again.
"""
import asyncio
import time

import pytest

from test_core import make_app, run


def _finished_task(app, text="the answer"):
    tid = app.store.task_create("a fare", "find the fare", origin_msg=1)
    app.store.task_finish(tid, "done", text, [])
    # the sweep gives the loop the first 60 seconds; a crashed pass is older
    app.store.db.execute("UPDATE tasks SET finished=? WHERE id=?",
                         (time.time() - 120, tid))
    app.store.db.commit()
    return tid


def test_the_answer_path_claims_before_it_speaks(tmp_path):
    """Kill the send: the claim must already be in the store."""
    app, srv = make_app(tmp_path, [])
    tid = _finished_task(app)
    seen = {}

    async def die(text, **kw):
        seen["claim"] = app.store.kv_get(f"delivery_sending:{tid}", "")
        raise RuntimeError("the process died in the send")

    app.tg.send = die
    try:
        with pytest.raises(RuntimeError):
            run(app._deliver({"task_id": tid, "ok": True,
                              "text": "the answer", "files": []}))
    finally:
        srv.stop()
    assert seen.get("claim"), "the answer path spoke without claiming"


def test_a_row_whose_pass_died_is_closed_unconfirmed_not_said_again(tmp_path):
    app, srv = make_app(tmp_path, [])
    tid = _finished_task(app)

    async def die(text, **kw):
        raise RuntimeError("the process died in the send")

    # the loop's own pass dies inside the send, so the claim it took is the
    # only evidence that the answer may have gone
    app.tg.send = die
    try:
        with pytest.raises(RuntimeError):
            run(app._deliver({"task_id": tid, "ok": True,
                              "text": "the answer", "files": []}))
        assert app.store.kv_get(f"delivery_sending:{tid}", ""), \
            "the claim did not outlive the dead pass"
        del app.tg.send                    # the next boot has a working channel
        run(app._delivery_sweep())
    finally:
        srv.stop()
    assert app.tg.sent == [], app.tg.sent          # nothing said again
    assert app.store.task_get(tid)["delivered"], "the row stayed open"


def test_a_normal_delivery_leaves_no_claim_behind(tmp_path):
    """The claim is released on the way out, so the next pass may decide."""
    app, srv = make_app(tmp_path, [])
    tid = _finished_task(app)
    try:
        run(app._deliver({"task_id": tid, "ok": True,
                          "text": "the answer", "files": []}))
    finally:
        srv.stop()
    assert not app.store.kv_get(f"delivery_sending:{tid}", "")
    assert app.store.task_get(tid)["delivered"]
