"""The stop actually stops the work, not a flag and not a row (12-18).

Row 7 of the comparison was marked prose-only for a real reason: stubbing
`_stop_command`, `stop_all` and `subagent_cancel` left the tests around the
stop path green, so nothing showed a check depended on what the stop path
does. `test_stop_cancels` asserts the reply says "Stopped" and that the task
row reads cancelled - both of which a stop that sets state and returns can
satisfy while the worker keeps running and delivers its result afterwards.

These two drive the chat path and then look at the work itself, with the
worker inside a real running shell command (not merely started), because a
stop that lands before any work exists proves nothing:

- the worker's asyncio task ends cancelled, and
- the result it would have produced never reaches him, checked by waiting
  past the point where the command would have finished and the answer landed.

Measured on this tree (12-18): with the command live, `stop_all` cancels the
worker in about 0.2s and the reply names it. The stop is not immediate in one
window - see docs/PROVENANCE.md for the row and the 30.5s measurement of a
stop that lands between the tool call and the subprocess registering.
"""
import asyncio

from solus import shellrun
from test_core import make_app, run


def _script(answer_after_sleep=30, answer="WORKER RESULT"):
    return {
        "front": [
            {"tool_calls": [("delegate_task", {"title": "slow",
                                               "brief": "b"})]},
            {"content": "On it."},
        ],
        "worker": [
            {"tool_calls": [("shell", {"command":
                                       f"sleep {answer_after_sleep}"})]},
            {"content": answer},
        ],
    }


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


async def _running_worker(app, tries=200):
    """The worker task, once its shell command is really running."""
    for _ in range(tries):
        if app.workers and any(p.poll() is None
                               for p in list(shellrun._LIVE.values())):
            return next(iter(app.workers.values()))
        await asyncio.sleep(0.05)
    return None


def test_the_running_worker_is_actually_cancelled(tmp_path):
    app, srv = make_app(tmp_path, _script())

    async def go():
        await app.handle({"text": "slow task", "message_id": 1})
        task = await _running_worker(app)
        assert task is not None, \
            "no command was running, so the stop had nothing to stop"
        # "cancel that" as well as "stop": both reach the one sweep
        await app.handle({"text": "cancel that", "message_id": 2})
        for _ in range(200):
            if task.done():
                break
            await asyncio.sleep(0.05)
        assert task.done(), "the stop left the worker running"
        assert task.cancelled(), \
            "the worker ended without being cancelled"

    run(asyncio.wait_for(go(), timeout=60))
    assert any(b.startswith("Stopped") for b in _texts(app)), _texts(app)
    assert "Nothing is running." not in _texts(app), _texts(app)
    srv.stop()


def test_the_stopped_work_never_arrives(tmp_path):
    """A flag can say stopped. Only the work being dead keeps the result from
    landing.

    THE WINDOW IS THE WORKER'S DEATH, NOT A CLOCK (#481). This used a `sleep 2`
    command and then slept 3.0s "past where the answer would have come", which
    made the test a bet that the box handles "/stop" inside two seconds. It
    does on an idle box and it did not on a loaded one: run 50761652385 (head
    964758ce) failed here 5.9s in with the worker's result in his texts,
    because the command had already finished before the stop was handled. The
    command is now the same 30s one the first test uses, so the stop always
    lands inside it, and what is waited for is the worker's own task ending
    cancelled - the state that is supposed to keep the result from landing.
    That the task really ends cancelled is the first test's assertion; this is
    the delivery side of it, and it no longer depends on how fast the box is.
    """
    app, srv = make_app(tmp_path, _script())     # the 30s command

    async def go():
        await app.handle({"text": "slow task", "message_id": 1})
        task = await _running_worker(app)
        assert task is not None, \
            "no command was running, so the stop had nothing to stop"
        await app.handle({"text": "stop", "message_id": 2})
        for _ in range(200):
            if task.done():
                break
            await asyncio.sleep(0.05)
        assert task.done(), ("the stop left the worker running, so nothing "
                             "here says the result would not have landed")
        await asyncio.sleep(1.0)    # the delivery loop's own beat

    run(asyncio.wait_for(go(), timeout=60))
    assert not any("WORKER RESULT" in b for b in _texts(app)), _texts(app)
    srv.stop()
