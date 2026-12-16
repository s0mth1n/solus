"""SIGUSR1 shows what a wedged process is doing, task by task.

Two py-spy dumps of the live hang showed an idle epoll, no Python frame and
no timer the loop wanted to fire. py-spy shows threads; it cannot show that
every loop task is gone, which is the one thing that would explain the
missing timers. This makes that answerable in one command, on the running
process, without changing what it does (main 12-16).
"""

import asyncio
import json
import os
import signal

from test_core import make_app


def _dump(app):
    with open(app._log_path, encoding="utf-8") as f:
        lines = [json.loads(ln) for ln in f if '"task_dump"' in ln]
    return lines[-1] if lines else None


def test_the_dump_names_every_task_and_counts_the_timers(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        async def go():
            async def parked():
                await asyncio.sleep(30)

            async def sleeper():
                await asyncio.sleep(30)

            a = asyncio.ensure_future(parked())
            b = asyncio.ensure_future(sleeper())
            await asyncio.sleep(0)
            app.__dict__["_loop"] = asyncio.get_running_loop()
            app.dump_tasks()
            for t in (a, b):
                t.cancel()
            await asyncio.sleep(0.05)

        asyncio.run(go())
        row = _dump(app)
        assert row is not None, "no task_dump line was written"
        joined = " ".join(row["tasks"])
        assert "parked" in joined and "sleeper" in joined, joined
        assert all("waiting" in r for r in row["tasks"]), row["tasks"]
        assert row["timers"] >= 1, row          # the sleeps are timers
        assert row["n"] >= 2, row
    finally:
        srv.stop()


def test_arming_is_a_no_op_when_there_is_no_running_loop(tmp_path):
    # the boot path calls this; off the loop's thread it must simply not arm
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        app.__dict__["_loop"] = None
        assert app.install_task_dump() is False
    finally:
        srv.stop()


def test_arming_on_a_running_loop_takes_the_signal(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        async def go():
            app.__dict__["_loop"] = asyncio.get_running_loop()
            armed = app.install_task_dump()
            app.dump_tasks()          # the handler itself, called directly
            return armed

        assert asyncio.run(go()) is True
        assert _dump(app) is not None
        signal.signal(signal.SIGUSR1, signal.SIG_DFL)   # leave the suite clean
    finally:
        srv.stop()


def test_the_dump_counts_a_nan_timer_and_still_names_the_real_earliest(tmp_path):
    """A NaN WHEN breaks the heap's order, so sorted() with a NaN key can put
    the bad handle anywhere and soon[0] can look clean. The count is what makes
    that answerable; min_in_s is taken over the handles that are not NaN, so a
    NaN cannot poison it, and soon_is_min says whether the first line read is
    the earliest or just happened to sort first (main 12-16)."""
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        async def go():
            loop = asyncio.get_running_loop()
            loop.call_later(30.0, lambda: None)
            loop.call_later(90.0, lambda: None)
            bad = loop.call_later(30.0, lambda: None)
            # a handle whose when is NaN, the shape a computed inf-inf delay
            # would leave in the heap
            bad._when = float("nan")
            app.__dict__["_loop"] = loop
            app.dump_tasks()

        asyncio.run(go())
        line = _dump(app)
        assert line["nan_whens"] == 1
        assert line["min_in_s"] is not None and line["min_in_s"] > 0
        assert line["max_in_s"] >= line["min_in_s"]
        # the NaN handle must not be able to drag the bounds around
        assert line["min_in_s"] <= 30.0
        assert isinstance(line["soon_is_min"], bool)
    finally:
        srv.stop()
