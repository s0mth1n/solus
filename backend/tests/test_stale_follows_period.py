"""A loop's quiet is judged against its own clock, not a fixed window.

The store budget sleeps six hours on the default config and had a one-hour
stale window, so for five hours of every six it read as stuck while it was
asleep exactly as it was told - and paged him once a window with "still
running but has done nothing for 359 minutes". The heartbeat has the same
hole above a sixty-minute interval. A loop he has turned off was reported
stuck for not turning at all (main 12-16).

The rule: a loop may be quiet for the allowance already in the registry,
which is how long one pass may take before the loop counts as hung, plus
its own sleep, because a sleep is not a pass. A loop that sleeps for none
of it keeps the allowance alone.
"""

import os
import time

from solus import loops
from test_core import make_app, run


def _fresh(app, **ages):
    """Every loop fresh, then the named ones pushed back by N seconds."""
    beats = app.__dict__.setdefault("_loop_beats", {})
    now = time.time()
    for name in loops.LOOPS:
        beats[name] = now
    for name, age in ages.items():
        beats[name] = now - age
    return now


def _drive(tmp_path, setup):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    said = []

    async def _capture(line):
        said.append(line)

    app._poll_say = _capture

    async def go():
        setup(app)
        await app._loop_stall_pass()

    try:
        run(go())
    finally:
        srv.stop()
    return app, said


def _listening(app):
    """Configure the app the way a listening one is (#327).

    `make_app` builds an app whose config has Telegram off and no token, and
    since #327 a poller the config turned off is not started at all - so there
    is no `poll` loop row, and a test that judges a poll loop's quiet cannot
    judge a loop that does not exist. The subject of these two tests is a poll
    loop that declares a long idle wait, so the app here has one.
    """
    app.cfg.telegram_on = True
    os.environ.setdefault(app.cfg.telegram_token_env, "123:test-token")
    return app


def _row(app, name):
    return {r["name"]: r for r in loops.state(app)}.get(name)


def test_the_rule_is_the_allowance_plus_the_loops_own_sleep(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        budget = loops.LOOPS["budget"]
        assert loops.period_s(app, budget) == app.cfg.budget_minutes * 60
        assert loops.stale_limit(app, budget) == (
            budget["stale_s"] + app.cfg.budget_minutes * 60)
        # a loop that sleeps for none of it keeps the allowance alone
        delivery = loops.LOOPS["delivery"]
        assert loops.period_s(app, delivery) == 0
        assert loops.stale_limit(app, delivery) == delivery["stale_s"]
        # and a fixed cadence is read straight off the registry
        assert loops.stale_limit(app, loops.LOOPS["watch"]) == (
            loops.LOOPS["watch"]["stale_s"] + 20)
    finally:
        srv.stop()


def test_a_six_hour_loop_is_not_stuck_an_hour_into_its_sleep(tmp_path):
    # his box: budget_minutes 360, one hour since its last pass, nothing
    # else wrong - it is asleep, and a sleep is not a stall
    app, said = _drive(tmp_path, lambda a: _fresh(a, budget=3600))
    assert app.cfg.budget_minutes == 360
    assert _row(app, "budget")["state"] == "alive"
    assert _row(app, "budget")["stale_s"] == 3600 + 6 * 3600
    assert said == [], said


def test_a_loop_that_missed_its_own_turn_is_still_reported(tmp_path):
    # eight hours without a turn is one whole period past its allowance:
    # the fix is not "stop watching the slow loops"
    app, said = _drive(tmp_path, lambda a: _fresh(a, budget=8 * 3600))
    assert _row(app, "budget")["state"] == "stuck"
    assert said, "a loop that missed its own turn went unmentioned"
    assert "store budget" in said[0].lower(), said[0]


def test_a_fast_loop_keeps_the_window_it_had(tmp_path):
    # the schedule runner wakes every 30s and may take 180s over a pass, so
    # its limit is 210s: a slow pass is not a hang, and 300s still is
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        _fresh(app, schedule=200)
        assert _row(app, "schedule")["state"] == "alive"
        _fresh(app, schedule=300)
        assert _row(app, "schedule")["state"] == "stuck"
    finally:
        srv.stop()


def test_the_heartbeat_above_an_hour_gets_its_period_too(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        app.cfg.heartbeat_minutes = 90
        _fresh(app, heartbeat=7200)         # two hours since its last turn
        row = _row(app, "heartbeat")
        assert row is not None, "an enabled heartbeat left the list"
        assert row["stale_s"] == 3600 + 90 * 60
        assert row["state"] == "alive"
        _fresh(app, heartbeat=9100)
        assert _row(app, "heartbeat")["state"] == "stuck"
    finally:
        srv.stop()


def test_a_loop_he_turned_off_is_not_watched_at_all(tmp_path):
    # heartbeat_minutes 0 means off, and boot never starts it; it was still
    # listed, so an hour after boot he was told the heartbeat had done
    # nothing for 61 minutes
    def setup(a):
        _fresh(a)
        a._boot_ts = time.time() - 3700     # up an hour, never started

    app, said = _drive(tmp_path, setup)
    assert app.cfg.heartbeat_minutes == 0
    assert _row(app, "heartbeat") is None
    assert said == [], said


def test_a_loop_that_declares_a_long_idle_wait_is_believed(tmp_path):
    # the loop says how long it is about to be quiet, the way Hermes's
    # startup watchdog is kicked before an idle wait; the registry's guess
    # at its cadence is only the fallback
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    _listening(app)
    try:
        _fresh(app, poll=400)
        assert _row(app, "poll")["state"] == "stuck"
        app._loop_waiting("poll", "the long poll, 600s out", seconds=600)
        row = _row(app, "poll")
        assert row["wait_s"] == 600
        assert row["stale_s"] == loops.LOOPS["poll"]["stale_s"] + 600
        assert row["state"] == "alive"
    finally:
        srv.stop()


def test_the_declaration_ends_when_the_loop_wakes(tmp_path):
    # a loop that woke up and then wedged must not keep the allowance it
    # was given for the sleep it has already finished
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    _listening(app)
    try:
        _fresh(app, poll=400)
        app._loop_waiting("poll", "the long poll, 600s out", seconds=600)
        assert _row(app, "poll")["state"] == "alive"
        app._beat("poll")                   # it woke
        app.__dict__["_loop_beats"]["poll"] = time.time() - 400
        assert _row(app, "poll")["wait_s"] == 0
        assert _row(app, "poll")["state"] == "stuck"
    finally:
        srv.stop()


def test_a_loop_with_no_known_cadence_keeps_the_fixed_window(tmp_path):
    # fail closed: no period and no declaration means the old window stands,
    # so a loop that sleeps silently is still watched the way it is today
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        assert loops.stale_limit(app, {"stale_s": 100}) == 100
        assert loops.stale_limit(app, {"stale_s": 100}, "nobody") == 100
    finally:
        srv.stop()
