"""Every background loop is listed, watched, and spoken for.

The poller got a supervisor because a dead one looked idle. The other loops
had the same hole. One registry now lists them with what each does and how
long it may be quiet; one supervisor restarts a dead one and says which;
one watch reports a loop that is alive but doing nothing; and a stop he
asked for says nothing, because it is not a failure (main 12-16).
"""

import asyncio
import textwrap
import time

import pytest

from solus import loops
from test_core import make_app, run

ROOT = "solus"


def _app(tmp_path, monkeypatch):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    monkeypatch.setattr(type(app), "LOOP_BACKOFF", (0.01, 0.01, 0.01,
                                                    0.01, 0.01))
    return app, srv


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_every_loop_in_the_code_is_registered():
    assert loops.unregistered(ROOT) == [], loops.unregistered(ROOT)
    # and the registry is not a museum: every wrapped loop has a function in
    # the table boot starts them from. This used to look for the loop's NAME
    # in run_forever's source, which a loop listed in the registry and never
    # given a function satisfied - the hole gate 3 found on 12-17. The table
    # is the thing that starts a loop, so the table is what is checked.
    import inspect
    from solus import agent as agentmod
    src = inspect.getsource(agentmod.Solus._loop_functions)
    for name, spec in loops.LOOPS.items():
        if not spec.get("wrapped"):
            continue
        assert f'"{name}":' in src, name
    run_src = inspect.getsource(agentmod.Solus.run_forever)
    assert "_loop_table_or_raise(self._loop_functions())" in run_src
    assert "self._loop_supervisor" in run_src
    assert "self._loop_stall_watch" in run_src


def test_a_new_loop_nobody_registered_fails_the_build(tmp_path):
    (tmp_path / "agent.py").write_text(textwrap.dedent('''
        class A:
            async def _brand_new_loop(self):
                while True:
                    await asyncio.sleep(1)
    '''), encoding="utf-8")
    assert loops.unregistered(str(tmp_path)) == ["_brand_new_loop"]


def test_two_dead_loops_each_get_their_own_plain_line(tmp_path,
                                                     monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)

    async def dead_schedule():
        raise RuntimeError("schedule broke")

    async def dead_delivery():
        raise RuntimeError("delivery broke")

    try:
        async def go():
            a = asyncio.create_task(
                app._loop_supervisor("schedule", dead_schedule))
            b = asyncio.create_task(
                app._loop_supervisor("delivery", dead_delivery))
            await asyncio.sleep(0.2)
            a.cancel()
            b.cancel()
        run(go())
        said = [t for t in _said(app) if "stopped (" in t]
        sched = [t for t in said if "schedule runner" in t]
        deliv = [t for t in said if "delivery loop" in t]
        assert len(sched) == 1, said
        assert len(deliv) == 1, said
        assert "schedule broke" in sched[0]
        assert "delivery broke" in deliv[0]
        assert "restarting it" in sched[0] and "restarting it" in deliv[0]
    finally:
        srv.stop()


def test_a_loop_that_keeps_dying_stops_and_names_itself(tmp_path,
                                                        monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)

    async def dead():
        raise RuntimeError("always broken")

    try:
        run(asyncio.wait_for(
            app._loop_supervisor("watch", dead), timeout=5))
        said = _said(app)
        assert len([t for t in said if "stopped (" in t]) == 1, said
        gave_up = [t for t in said if "stopped restarting it" in t]
        assert len(gave_up) == 1, said
        assert "watch loop" in gave_up[0]
        assert app.store.kv_get("loop_down:watch")
    finally:
        srv.stop()


def test_a_loop_that_stops_because_he_asked_says_nothing(tmp_path,
                                                         monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)

    async def ends():
        raise RuntimeError("shutting down")

    try:
        app._stopping = True

        async def go():
            await app._loop_supervisor("schedule", ends)
        run(go())
        assert _said(app) == [], _said(app)
        assert not app.store.kv_get("loop_down:schedule")
    finally:
        app._stopping = False
        srv.stop()


def test_a_loop_that_is_alive_but_stuck_is_reported_once_and_cleared(
        tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    # the schedule runner has not turned for ten times its limit
    app.__dict__.setdefault("_loop_beats", {})["schedule"] = \
        time.time() - 1800
    try:
        stuck = [r["name"] for r in loops.stuck(app)]
        assert "schedule" in stuck, stuck

        async def go():
            w = asyncio.create_task(app._loop_stall_watch())
            await asyncio.sleep(0.05)
            # it is said once, not every turn of the watch
            await asyncio.sleep(0.05)
            w.cancel()
        monkeypatch.setattr(asyncio, "sleep",
                            _instant(asyncio.sleep))
        run(go())
        said = [t for t in _said(app) if "done nothing for" in t]
        assert len(said) == 1, _said(app)
        assert "schedule runner" in said[0]
        # and when it moves again he hears that once too
        async def beat():
            app._beat("schedule")
            await asyncio.sleep(0)
        run(beat())
        said = [t for t in _said(app) if "moving again" in t]
        assert len(said) == 1, _said(app)
    finally:
        srv.stop()


def _instant(real):
    """sleep(0) instead of the real wait, so the 30s watch runs at once."""
    async def _s(sec, *a, **k):
        await real(0)
    return _s
