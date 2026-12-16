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

    async def go():
        await app._poll_supervisor()

    try:
        run(go())
        assert _log(app, "poll_returned_alone"), "the return must be logged"
        assert _log(app, "poll_gave_up"), "it must give up out loud"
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
    assert '_hold_task("loop:poll"' in src
    assert '_hold_task("loop:stall_watch"' in src
