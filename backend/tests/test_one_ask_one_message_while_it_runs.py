"""One ask, and a task that runs long: which messages, and what each says.

The triple this pins (main 12-17): one ask produced the app's start line, a
progress nudge four minutes later that said the same thing again, and the
result. The middle line carried nothing the first had not already said.

So the first progress line waits ten minutes, each later one carries a new
elapsed figure, and a single task sends at most progress_cap of them before it
is quiet until the result. Deleting the elapsed figure makes every line
identical and the dedupe swallows them, which is why the count reds when the
figure goes; a repeated figure reds it the same way.
"""
import asyncio
import itertools
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_core import make_app  # noqa: E402


def run(c):
    return asyncio.run(c)


def _script(sleep_s: float):
    return {
        "front": [
            {"tool_calls": [("delegate_task", {"title": "slow thing",
                                               "brief": "b"})]},
            {"content": "On it."},
        ],
        "worker": [
            {"tool_calls": [("shell", {"command": "sleep %s" % sleep_s})]},
            {"content": "worker done"},
        ],
    }


def _drive(tmp_path, sleep_s, wait_for=("orker done",), ack_delay=None):
    app, srv = make_app(tmp_path, _script(sleep_s))
    if ack_delay is not None:
        app.cfg.ack_delay_s = ack_delay
    sent = []
    orig = app.tg.send

    async def send(t, *a, **k):
        sent.append(str(t))
        return await orig(t, *a, **k)
    app.tg.send = send

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "do the slow thing", "message_id": 1})
            for _ in range(400):
                if all(any(w in m for m in sent) for w in wait_for):
                    await asyncio.sleep(0.2)
                    return
                await asyncio.sleep(0.05)
            raise AssertionError("the result never arrived: %r" % (sent,))
        finally:
            delivery.cancel()
    run(go())
    srv.stop()
    return app, sent


def test_a_task_that_finishes_inside_the_tick_says_one_thing(tmp_path):
    """ONE MESSAGE, AND IT IS THE RESULT (main 12-17, owner instruction).

    This used to assert two: a "Working on" start line and then the result.
    That shape was removed on purpose - routine progress on delegated work
    does not come to him; only decisions, blockers, API changes and test
    results do - so an ack two seconds before the result is exactly the noise
    he said he does not want, and the ack is what makes a fast turn look like
    the triple again.

    The product is right and the old expectation was wrong; this is the
    assertion it should have been. The other half of the same line is
    test_a_task_that_outlasts_the_tick_gets_exactly_one_ack below, because a
    set that pins only the silence would let a task that outlasts the tick go
    unannounced.
    """
    # THE HOLD THE PRODUCT SHIPS, NOT THE SUITE'S (12-19). make_cfg shortens
    # the start line's hold to 0.05s for every test, so here the line fired
    # long before a 0.4s task could answer and the drive measured the suite's
    # setting: two messages. Whether a fast task says one thing is a question
    # about the shipped hold, so this drive runs on Config's own default.
    from solus.config import Config
    shipped = Config.__dataclass_fields__["ack_delay_s"].default
    assert shipped > 0.4, shipped
    _app, sent = _drive(tmp_path, 0.4, ack_delay=shipped)
    assert len(sent) == 1, sent
    assert "orker done" in sent[0], sent
    assert not any("Working on" in m for m in sent), sent
    assert not any("Still on it" in m for m in sent), sent
    # TEN MINUTES, NOT FOUR: the default is the thing this pins - four minutes
    # after the ask is noise, and 240 was the number that produced the triple.
    assert _app.progress_after >= 600, _app.progress_after


def test_a_task_that_outlasts_the_tick_gets_exactly_one_ack(tmp_path):
    """The other side of the same line: silence is for a FAST finish only.

    A task that is still running when the delivery tick comes round is
    announced once - one line, not one per tick - and then the result. Pinning
    only the fast case would let the ack disappear altogether and every test
    here would still pass.
    """
    _app, sent = _drive(tmp_path, 3.0, wait_for=("Working on", "orker done"))
    acks = [m for m in sent if m.startswith("Working on")]
    assert len(acks) == 1, sent
    assert sum("orker done" in m for m in sent) == 1, sent


def test_a_long_task_says_the_elapsed_time_then_goes_quiet(tmp_path):
    """Three lines at ten, twenty and thirty minutes, each carrying a figure
    the last one did not, and then silence until the result - no fourth."""
    app, _sent = make_app(tmp_path, _script(1.2))
    sent = []
    orig = app.tg.send

    async def send(t, *a, **k):
        sent.append(str(t))
        return await orig(t, *a, **k)
    app.tg.send = send
    app.progress_after = 0.05
    app.progress_every = 0.05
    app.progress_cap = 3
    # the clock the elapsed figure reads: ten minutes per line
    base = time.time()
    ticks = itertools.count(1)
    app._clock = lambda: base + 600 * next(ticks)

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "do the slow thing", "message_id": 1})
            for _ in range(400):
                if any("orker done" in m for m in sent):
                    await asyncio.sleep(0.2)
                    return
                await asyncio.sleep(0.05)
            raise AssertionError("the result never arrived: %r" % (sent,))
        finally:
            delivery.cancel()
    run(go())

    nudges = [m for m in sent if m.startswith("Still on it")]
    assert len(nudges) == 3, sent
    assert nudges[0].endswith("minutes so far."), nudges
    assert len(set(nudges)) == 3, nudges
    # the result is the last thing said
    assert "orker done" in sent[-1], sent


def test_a_two_hour_task_says_the_three_then_one_an_hour(tmp_path):
    """Three lines at ten, twenty and thirty minutes, then hourly for as long
    as it runs - a task that has run two hours says so twice, not once at
    thirty minutes and then nothing (main 12-17)."""
    app, _s = make_app(tmp_path, _script(0.6))
    sent = []
    orig = app.tg.send

    async def send(t, *a, **k):
        sent.append(str(t))
        return await orig(t, *a, **k)
    app.tg.send = send
    app.progress_after = 0.05
    app.progress_every = 0.05
    app.progress_hourly = 0.05
    app.progress_cap = 3
    # the figure each line carries: ten, twenty and thirty minutes, then an
    # hour and two hours
    # after the fifth mark the clock keeps returning the same figure, so any
    # further attempt is deduped by the product's own rule and the count stays
    # at five whatever the loop timing is
    marks = itertools.chain([600, 1200, 1800, 3600, 7200],
                            itertools.repeat(7200))
    base = {}

    def clock():
        if "created" not in base:
            base["created"] = float(app.store.db.execute(
                "SELECT created FROM tasks ORDER BY id DESC LIMIT 1"
            ).fetchone()[0])
        return base["created"] + next(marks)
    app._clock = clock

    async def go():
        delivery = asyncio.create_task(app._delivery_loop())
        try:
            await app.handle({"text": "do the slow thing", "message_id": 1})
            for _ in range(400):
                if any("orker done" in m for m in sent):
                    await asyncio.sleep(0.2)
                    return
                await asyncio.sleep(0.05)
            raise AssertionError("the result never arrived: %r" % (sent,))
        finally:
            delivery.cancel()
    run(go())

    nudges = [m for m in sent if m.startswith("Still on it")]
    assert len(nudges) == 5, sent
    assert "10 minutes" in nudges[0], nudges
    assert "20 minutes" in nudges[1], nudges
    assert "30 minutes" in nudges[2], nudges
    assert "60 minutes" in nudges[3], nudges
    assert "120 minutes" in nudges[4], nudges
    assert len(set(nudges)) == 5, nudges
    assert "orker done" in sent[-1], sent
