"""A stop is a real stop: the work ends, and the number is what stopped.

Board row 7 was unverified because stubbing _stop_command, stop_all and
subagent_cancel left its test green: it asserted a reply, never the work. These
drive the effects instead.

The mechanism is ported from NousResearch/hermes-agent gateway/stop_processes.py
(MIT): chat_process_ids fixes the set of running work NOW, before the stop
yields, so work that starts afterwards keeps its own; stop_chat_processes runs
the kill off the event loop because each one waits out a stop grace period;
stopped_reply counts what actually stopped rather than what was looked at.
"""
import asyncio
import time

from test_core import make_app


def _drive(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=30))


def test_stop_ends_a_running_worker_and_counts_it(tmp_path):
    """The row's real behaviour: a running task stops, the row says so, and
    the count is not zero. A stub that returns 0 leaves the task running and
    this reds - which is the point: the old test could not tell."""
    app, srv = make_app(tmp_path, {"front": [], "worker": []})

    async def go():
        tid = app.store.task_create("check the deploy", "check it")
        worker = asyncio.create_task(asyncio.sleep(30))
        app.workers[tid] = worker
        await asyncio.sleep(0)
        out = await app._app_control("stop")
        await asyncio.sleep(0)
        return tid, worker, out

    try:
        tid, worker, out = _drive(go())
    finally:
        srv.stop()
    assert out["stopped"] >= 1, out
    assert worker.cancelled(), "the worker task was left running"
    assert app.store.task_get(tid)["status"] == "cancelled"


def test_stop_takes_its_set_before_it_yields(tmp_path):
    """Fixed NOW (chat_process_ids).

    The stop awaits while it kills running commands, off the loop. Work that
    starts inside that window was not in the set it decided on, so it is not
    swept up by a stop that happened before it existed. Read the lists after
    the await instead of before it and this reds: the late turn is cancelled
    by a stop that never knew about it.
    """
    app, srv = make_app(tmp_path, {"front": [], "worker": []})
    late = {}

    async def go():
        first = app.store.task_create("was running", "was running")
        app.workers[first] = asyncio.create_task(asyncio.sleep(30))
        await asyncio.sleep(0)

        async def arrives_during_the_stop():
            await asyncio.sleep(0.05)      # the stop is inside its kill now
            tid = app.store.task_create("arrived during the stop",
                                       "arrived during the stop")
            app.workers[tid] = asyncio.create_task(asyncio.sleep(30))
            late["tid"] = tid
            late["worker"] = app.workers[tid]

        asyncio.create_task(arrives_during_the_stop())
        await app._app_control("stop")
        await asyncio.sleep(0.2)
        # read the verdict HERE: asyncio.run cancels whatever is left at
        # shutdown, so asking afterwards would measure the harness, not the
        # stop
        late["cancelled_after_stop"] = late["worker"].cancelled()
        late["row_status"] = app.store.task_get(late["tid"])["status"]
        return first

    import solus.shellrun as shellrun
    real = shellrun.kill_running
    shellrun.kill_running = lambda: (time.sleep(0.2), 0)[1]   # a slow kill
    try:
        first = _drive(go())
    finally:
        shellrun.kill_running = real
        srv.stop()
    assert app.store.task_get(first)["status"] == "cancelled"
    assert late.get("worker") is not None, "the late task never started"
    assert late["cancelled_after_stop"] is False, (
        "a task that started during the stop was cancelled by it")
    assert late["row_status"] == "running"
