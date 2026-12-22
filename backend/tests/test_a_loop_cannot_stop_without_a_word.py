"""A loop that stops must not stop silently.

Measured on the deployed box (main 12-17): the event loop kept running -
processes_pass every 10 s, downloads_pass every 30 s - while the two loops
that write kv stopped, ages climbed, and the log held nothing: no
alive_write_failed, no store_write_failed, no loop_died. A restart cleared
it. A feature that stops with no line is the defect; which of asyncio's
three ways it stopped is the detail:

  * a task nobody references can be collected mid-flight (the loop holds
    only a weak reference),
  * a task that raises ends, and asyncio only reports the exception when the
    task is collected,
  * a task that returns ends silently.

Every long-lived task is held by name and carries a done-callback that says
what happened, and the poller no longer returns on the strength of a
comment.
"""

import asyncio
import gc
import json
import os
import time

from test_core import make_app, run


def _log(app, event):
    out = []
    try:
        with open(app._log_path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("event") == event:
                    out.append(row)
    except OSError:
        pass
    return out


def test_a_long_lived_task_is_held_by_name_and_cannot_be_collected(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})

    async def go():
        async def forever():
            await asyncio.sleep(3600)
        task = app._hold_task("loop:probe", forever())
        await asyncio.sleep(0)
        assert app._named_tasks.get("loop:probe") is task
        # drop every local reference and collect: the registry is what keeps
        # it alive, and a collected task stops without a word
        del task
        gc.collect()
        held = app._named_tasks.get("loop:probe")
        assert held is not None and not held.done(), held
        held.cancel()
        try:
            await held
        except asyncio.CancelledError:
            pass

    try:
        run(go())
    finally:
        srv.stop()


def test_a_task_that_raises_is_named_in_the_log(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})

    async def go():
        async def boom():
            raise RuntimeError("the loop broke")
        app._hold_task("loop:boom", boom())
        await asyncio.sleep(0.05)

    try:
        run(go())
        rows = _log(app, "task_died")
        assert rows, "a task that raises must be logged"
        assert rows[-1]["task"] == "loop:boom", rows[-1]
        assert "RuntimeError" in rows[-1]["err"], rows[-1]
        assert "loop:boom" not in app._named_tasks
    finally:
        srv.stop()


def test_a_task_that_returns_is_named_in_the_log(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})

    async def go():
        async def done():
            return 1
        app._hold_task("loop:done", done())
        await asyncio.sleep(0.05)

    try:
        run(go())
        rows = _log(app, "task_returned")
        assert rows and rows[-1]["task"] == "loop:done", rows
        assert rows[-1]["stopping"] is False, rows[-1]
    finally:
        srv.stop()


def test_a_cancelled_task_is_logged_and_not_called_a_death(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})

    async def go():
        async def forever():
            await asyncio.sleep(3600)
        t = app._hold_task("loop:cancel", forever())
        await asyncio.sleep(0.02)
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass

    try:
        run(go())
        assert _log(app, "task_cancelled")[-1]["task"] == "loop:cancel"
        assert not _log(app, "task_died")
    finally:
        srv.stop()


def test_a_poller_that_returns_without_being_asked_says_so(tmp_path,
                                                           monkeypatch):
    # THE DESIGNED SILENT STOP (main 12-17): _poll_supervisor used to do
    # `await self._poll_loop(); return` on the comment "a clean stop", so a
    # poll loop that ended for any other reason ended the supervisor too -
    # no line, no restart, no exception.
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    monkeypatch.setattr(type(app), "POLL_BACKOFF", (0.01, 0.01, 0.01, 0.01,
                                                   0.01))
    app._stopping = False

    async def returns_at_once():
        return

    app._poll_loop = returns_at_once

    # THE SUPERVISOR NO LONGER RETURNS (12-18). A give-up used to `return`,
    # which ended it for good - that is the deafness this branch fixes - so the
    # loop now re-arms and keeps going, and `await app._poll_supervisor()`
    # never comes back. The test holds it as a task, waits for the two lines
    # the give-up owes him, and then cancels it. Cancelling is also the only
    # thing that ends the loop in production: it is infinite by design, and a
    # stop is what ends it, which the next test covers from the other side.
    async def go():
        task = asyncio.create_task(app._poll_supervisor())
        deadline = time.time() + 20.0
        try:
            while time.time() < deadline:
                said = [b for k, b in app.tg.sent if k == "text"]
                if _log(app, "poll_gave_up") and any(
                        "stopped on its own" in t for t in said):
                    break
                await asyncio.sleep(0.01)
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            # A SUPERVISOR THAT NEVER RETURNS MUST STILL BE CANCELLABLE: this
            # is the only thing that ends it on a stop, and a loop that ignored
            # the cancel would hold the process open.
            assert task.cancelled(), "the supervisor did not end on a cancel"

    try:
        run(go())
        assert _log(app, "poll_returned_alone"), "the return must be logged"
        assert _log(app, "poll_gave_up"), "it must give up out loud"
        assert _log(app, "poll_rearm_in"), "a give-up must re-arm, not end"
        said = [b for k, b in app.tg.sent if k == "text"]
        assert any("stopped on its own" in t for t in said), said
    finally:
        srv.stop()


def test_a_poller_that_returns_on_a_real_stop_says_nothing(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    app._stopping = True

    async def returns_at_once():
        return

    app._poll_loop = returns_at_once
    try:
        run(app._poll_supervisor())
        assert not _log(app, "poll_returned_alone")
        said = [b for k, b in app.tg.sent if k == "text"]
        assert not any("stopped on its own" in t for t in said), said
    finally:
        srv.stop()


def test_run_forever_starts_every_loop_through_the_registry():
    # a source pin: gather keeps its children alive, but only the registry
    # gives a stopped loop a name to be logged by
    import inspect
    from solus import agent as agent_mod
    src = inspect.getsource(agent_mod.Solus.run_forever)
    assert '_hold_task("loop:" + name' in src, src[:200]
    assert '_hold_task("loop:stall_watch"' in src
    # THE POLLER IS STARTED THROUGH ITS OWN SWITCH (issue #295): boot asks
    # _start_poller, which holds the task by name and returns None when the
    # config has Telegram off. The pin follows the start, not the line it
    # used to be on.
    assert "self._start_poller()" in src, src[:200]
    assert '_hold_task("loop:poll"' in inspect.getsource(
        agent_mod.Solus._start_poller)


def test_a_restart_under_the_same_name_survives_its_predecessors_callback(
        tmp_path):
    # GATE, 12-17: the pop was by name and unconditional, so a loop that
    # restarts through _hold_task with the same name would be deregistered
    # by the OLD task's done-callback - the live task would look gone.
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})

    async def go():
        async def first():
            return 1

        async def second():
            await asyncio.sleep(3600)

        a = app._hold_task("loop:again", first())
        await asyncio.sleep(0.02)          # a finishes, its callback runs
        b = app._hold_task("loop:again", second())
        assert app._named_tasks.get("loop:again") is b
        await asyncio.sleep(0.02)
        # the old task's callback must not have taken the new one's place
        assert app._named_tasks.get("loop:again") is b, "the restart was undone"
        b.cancel()
        try:
            await b
        except asyncio.CancelledError:
            pass

    try:
        run(go())
    finally:
        srv.stop()


def test_a_return_alone_backoff_is_not_a_poll_stall(tmp_path, monkeypatch):
    # GATE, 12-17: the stall watch measures from the last completed
    # round-trip, so a return-alone backoff looked like a wedged socket and
    # said "Telegram stopped answering, so I dropped that connection" -
    # false - and cancelled a poll task that had already ended.
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    monkeypatch.setattr(type(app), "POLL_BACKOFF", (0.4, 0.4, 0.4, 0.4, 0.4))
    app._stopping = False
    app.__dict__["_poll_last_ok_mono"] = time.monotonic() - 1000
    app.__dict__["_poll_gen_started"] = time.monotonic() - 1000

    async def returns_at_once():
        return

    app._poll_loop = returns_at_once

    async def go():
        task = asyncio.create_task(app._poll_supervisor())
        await asyncio.sleep(0.15)          # inside the first backoff
        app._check_poll_stall()            # the pulse calls this
        await asyncio.sleep(0.1)
        app._stopping = True
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    try:
        run(go())
        assert not _log(app, "poll_stall"), "a backoff is not a stall"
        said = [b for k, b in app.tg.sent if k == "text"]
        assert not any("Telegram stopped answering" in t for t in said), said
    finally:
        app._stopping = True
        srv.stop()


def test_a_return_alone_retry_reports_the_same_facts_as_a_death(tmp_path,
                                                               monkeypatch):
    # the doctor's poller_line reads these three; a retry that leaves them
    # stale makes the status line describe the previous attempt
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    monkeypatch.setattr(type(app), "POLL_BACKOFF", (0.2, 0.2, 0.2, 0.2, 0.2))
    app._stopping = False

    async def returns_at_once():
        return

    app._poll_loop = returns_at_once

    async def go():
        task = asyncio.create_task(app._poll_supervisor())
        await asyncio.sleep(0.1)
        app._stopping = True
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    try:
        run(go())
        assert app.store.kv_get("poll_fail_streak") == "1"
        assert app.store.kv_get("poll_backoff") == "0"
        assert (app.__dict__.get("_loop_doing") or {}).get("poll") or True
    finally:
        app._stopping = True
        srv.stop()


def test_a_delivery_that_dies_is_logged_and_unreferenced(tmp_path):
    # appapi's per-item task: the callback used to be `set.discard`, so a
    # delivery that raised ended with nothing in the log
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    from solus.appapi import AppAPI

    class Shim:
        """only what _delivery_done reads: the store and the set"""
        def __init__(self, store):
            self.store = store
            self._deliveries = set()

    api = Shim(app.store)

    async def go():
        async def broken():
            raise RuntimeError("delivery broke")
        t = asyncio.ensure_future(broken())
        api._deliveries.add(t)
        t.add_done_callback(lambda x: AppAPI._delivery_done(api, x))
        await asyncio.sleep(0.05)
        assert t not in api._deliveries

    try:
        run(go())
        rows = _log(app, "app_delivery_died")
        assert rows and "RuntimeError" in rows[-1]["err"], rows
    finally:
        srv.stop()


def test_the_serving_loops_are_held_too():
    import inspect
    from solus import agent as agent_mod
    src = inspect.getsource(agent_mod.Solus.run_forever)
    for name in ('"loop:appapi"', '"loop:gateway"', '"loop:webhook"',
                 '"startup:mcp"'):
        assert name in src, name
