"""A stall notice is sent only while the stall is real, and never asks him
to do the app's job.

On his box at 14:49 the bot said "the heartbeat is still running but has
done nothing for 14 minutes ... if it stays quiet, restart me." He did
nothing and it recovered by itself. Two things were wrong: the notice was
about a condition that had already ended by the time he read it, and it
asked him to restart a bot that was answering fine (main 12-16).

Three pins: a loop that has not had its first tick is starting, not stuck;
a stall that clears before the notice goes out is dropped and recorded; and
no line the app sends about itself tells him to restart it.
"""

import asyncio
import time

from solus import loops
from test_core import make_app, run


def _drive(tmp_path, setup):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    said = []

    async def _capture(line):
        said.append(line)

    app._poll_say = _capture

    async def go():
        setup(app)
        await app._loop_stall_pass()
        await asyncio.sleep(0.1)

    try:
        run(go())
    finally:
        srv.stop()
    return app, said


def test_a_loop_that_has_just_started_beats_before_its_first_tick(tmp_path):
    # the heartbeat, the health watch and the store budget sleep a whole
    # interval before their first beat: their only age was the uptime, so a
    # bot up for fourteen minutes said the heartbeat had done nothing for
    # fourteen minutes about a loop that was simply waiting
    app, _said = _drive(tmp_path, lambda a: None)

    async def _start():
        async def sleepy():
            await asyncio.sleep(3600)
        t = asyncio.ensure_future(app._loop_supervisor("budget", sleepy))
        await asyncio.sleep(0.05)
        beat = app.__dict__.get("_loop_beats", {}).get("budget")
        t.cancel()
        return beat

    beat = run(_start())
    assert beat, "a loop that has just started did not beat"


def test_a_stall_that_clears_before_the_notice_is_dropped(tmp_path):
    real = loops.stuck

    def _setup(app):
        app._boot_ts = time.time() - 5000
        app.__dict__.setdefault("_loop_beats", {})["schedule"] = (
            time.time() - 400)
        for n in loops.LOOPS:       # every other loop is healthy
            if n != "schedule":
                app.__dict__["_loop_beats"][n] = time.time() - 5
        calls = {"n": 0}

        def two_looks(a, now=None):
            calls["n"] += 1
            if calls["n"] == 1:
                return real(a, now)
            a.__dict__["_loop_beats"]["schedule"] = time.time()
            return [r for r in real(a, now) if r["name"] == "schedule"]
        loops.stuck = two_looks

    try:
        app, said = _drive(tmp_path, _setup)
    finally:
        loops.stuck = real
    assert said == [], said
    log = open(app._log_path).read()
    assert "loop_stall_dropped" in log      # the drop is on the record


def test_a_live_stall_is_still_reported_and_asks_him_for_nothing(tmp_path):
    def _setup(app):
        app._boot_ts = time.time() - 5000
        app.__dict__.setdefault("_loop_beats", {})["schedule"] = (
            time.time() - 400)
        for n in loops.LOOPS:       # every other loop is healthy
            if n != "schedule":
                app.__dict__["_loop_beats"][n] = time.time() - 5

    _app, said = _drive(tmp_path, _setup)
    assert said, "a live stall said nothing"
    line = said[-1]
    assert "schedule runner" in line, line
    assert "restart me" not in line.lower(), line
    assert "nothing for you to do" in line, line


def _drive_again(app):
    """Run one more stall pass on the same app."""
    said = []

    async def _capture(line):
        said.append(line)

    app._poll_say = _capture

    async def go():
        await app._loop_stall_pass()
        await asyncio.sleep(0.05)

    run(go())
    return app, said


def test_the_same_loop_is_not_paged_twice_in_the_window(tmp_path):
    # seven notices in a day, five about one loop: a notice that arrives
    # that often stops being information and teaches him to ignore the one
    # that matters (main 12-16)
    def _setup(app):
        app._boot_ts = time.time() - 5000
        for n in loops.LOOPS:
            app.__dict__.setdefault("_loop_beats", {})[n] = time.time() - 5
        app.__dict__["_loop_beats"]["schedule"] = time.time() - 400

    app, said = _drive(tmp_path, _setup)
    assert len(said) == 1, said
    # the same loop, still stuck, a minute later: recorded, not sent
    app.__dict__["_loop_beats"]["schedule"] = time.time() - 400
    app.store.kv_set("loop_stuck:schedule", "")      # the once-per-stall flag
    _app, said2 = _drive_again(app)
    assert said2 == [], said2
    log = open(app._log_path).read()
    assert "loop_stall_repeat" in log


def test_another_loop_is_still_reported_inside_the_window(tmp_path):
    # the window is per loop: one sick loop cannot mask another
    def _setup(app):
        app._boot_ts = time.time() - 5000
        for n in loops.LOOPS:
            app.__dict__.setdefault("_loop_beats", {})[n] = time.time() - 5
        app.store.kv_set("loop_stuck_said:schedule", str(time.time() - 60))
        app.__dict__["_loop_beats"]["watch"] = time.time() - 400

    _app, said = _drive(tmp_path, _setup)
    assert said, "a different loop inside the window was suppressed"
    assert "watch loop" in said[-1], said[-1]


def test_the_same_loop_speaks_again_after_the_window(tmp_path):
    def _setup(app):
        app._boot_ts = time.time() - 5000
        for n in loops.LOOPS:
            app.__dict__.setdefault("_loop_beats", {})[n] = time.time() - 5
        app.store.kv_set("loop_stuck_said:schedule",
                         str(time.time() - 7 * 3600))
        app.__dict__["_loop_beats"]["schedule"] = time.time() - 400

    _app, said = _drive(tmp_path, _setup)
    assert said, "nothing was said after the window had passed"
    assert "schedule runner" in said[-1], said[-1]
