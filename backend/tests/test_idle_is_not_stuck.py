"""A loop that has never been given work is not a loop that failed.

On his box the card sweep was reported stuck every five to ten minutes for
six minutes of silence at a time, and the reason was nothing: no approval
card had ever been created on that machine, so there was nothing for the
sweep to expire and doing nothing was exactly right. The sweep also never
beat at all, so the registry had no way to tell its silence from its death
(main 12-16).

Three states, and only the third may speak: never had work, had work and
finished it, had work and did not finish it. For the card sweep the work is
an open card whose window has closed, so the check asks that question, not
whether the loop ticked.
"""

import asyncio
import os

import pytest
import time

from stick import loops
from test_core import make_app, run


def _quiet_everything_but(app, name, age_s):
    """Every loop fresh, the named one stale - his shape of the box."""
    beats = app.__dict__.setdefault("_loop_beats", {})
    now = time.time()
    for name_ in loops.LOOPS:
        beats[name_] = now
    beats[name] = now - age_s


def _trace(app, event):
    try:
        with open(app._log_path, "r", encoding="utf-8") as f:
            return [ln for ln in f if '"' + event + '"' in ln]
    except OSError:
        return []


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


def _card(app, expires_in, **extra):
    pend = {"mid": "m1", "summary": "Send the invoice to Priya",
            "expires": time.time() + expires_in, "granted": False,
            "event": asyncio.Event()}
    pend.update(extra)
    app.pending_approvals["t1"] = pend
    return pend


@pytest.mark.greencheck_targets("stick/agent.py")
def test_his_box_hears_nothing_about_a_card_sweep_with_no_cards(tmp_path):
    # no card has ever existed here, so the sweep has nothing to expire and
    # its silence is the correct state - the notice must not go out
    app, said = _drive(
        tmp_path, lambda a: _quiet_everything_but(a, "approval", 400))
    assert app.pending_approvals == {}
    assert said == [], said
    assert not app.store.kv_get("loop_stuck:approval")
    assert _trace(app, "loop_idle_not_stuck"), "the skip was not recorded"


@pytest.mark.greencheck_targets("stick/agent.py")
def test_a_card_whose_window_closed_and_was_not_closed_still_speaks(tmp_path):
    # this is the stuck case: the sweep had work - an open card past its
    # window - and did not close it, so the watchdog still says so
    def setup(a):
        _quiet_everything_but(a, "approval", 400)
        _card(a, -60)

    app, said = _drive(tmp_path, setup)
    assert said, "a real stall went unmentioned"
    assert "card" in said[0].lower(), said[0]


@pytest.mark.greencheck_targets("stick/agent.py")
def test_an_expired_card_the_sweep_already_closed_is_not_work(tmp_path):
    # it had work and finished it: closed cards are not pending work
    def setup(a):
        _quiet_everything_but(a, "approval", 400)
        _card(a, -60, answered=True)

    app, said = _drive(tmp_path, setup)
    assert said == [], said


@pytest.mark.greencheck_targets("stick/agent.py")
def test_the_card_sweep_beats_on_its_first_tick(tmp_path):
    # it never beat at all, so the registry could not tell its silence from
    # its death; now it beats before it does anything else
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    try:
        async def go():
            task = asyncio.ensure_future(app._approval_loop())
            await asyncio.sleep(0.05)
            task.cancel()
            await asyncio.sleep(0)

        run(go())
        beats = loops.beats(app)
        assert "approval" in beats, beats
        assert beats["approval"] > float(getattr(app, "_boot_ts", 0) or 0)
        rows = {r["name"]: r for r in loops.state(app)}
        assert rows["approval"]["state"] != "never"
    finally:
        srv.stop()


@pytest.mark.greencheck_targets("none")     # a source pin: no code runs
def test_the_other_two_silent_loops_beat_as_well():
    # the health watch and the budget loop had the same hole; a source pin,
    # because starting them needs a full watch and a store to measure
    here = os.path.dirname(os.path.abspath(__file__))
    src = open(os.path.join(here, "..", "stick", "agent.py"),
               encoding="utf-8").read()
    for name in ("selfmon", "budget"):
        assert '_beat("' + name + '")' in src, name
