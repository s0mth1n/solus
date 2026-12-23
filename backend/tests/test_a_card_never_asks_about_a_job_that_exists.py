"""A card asks about the future. When its subject already happened, it is
not a decision, so it is not asked, not delivered at the window end and not
counted (#494).

The live round: a job was approved, created, held for quiet hours and fired
at the window end, and the window end also put a card on his screen asking
"Okay to run this?" for that same job, followed by "1 approval waiting on
you". The `schedules` row is the authority on whether the action happened;
the card is only a request to make it happen.
"""
import asyncio
import time
from datetime import datetime, timedelta, timezone

from test_core import make_app

IST = timezone(timedelta(hours=5, minutes=30))
QUIET = (23, 16)
WHEN, JOB = "every day at 15:59", "say good night"
CARD_BODY = ("Okay to run this?\nexact command:\n"
             "> schedule: every day at 15:59 -> say good night\n"
             "> Runs unattended with reduced tools: no shell, phone.\n\n"
             "I ask about this one every time: there is no exact key for it.")


class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at


def _at(hour, minute=0, second=0):
    return datetime(2026, 12, 17, hour, minute, second, tzinfo=IST)


def _boot(tmp_path, monkeypatch, at=_at(15, 58, 44)):
    clock = Clock(at.timestamp())
    monkeypatch.setattr(time, "time", clock)
    app, srv = make_app(tmp_path, {"front": [{"content": "done"}],
                                   "worker": [{"content": "Good night."}]})
    app.cfg.timezone = "Asia/Calcutta"
    app.cfg.quiet_start, app.cfg.quiet_end = QUIET
    app._local_now = lambda ts=None: datetime.fromtimestamp(
        ts if ts is not None else clock.at, IST)
    app.traces = []
    app.trace = lambda ev, **kw: app.traces.append((ev, kw))
    app._stopping = False
    app._schedule_runs = set()
    app.store.db.execute("DELETE FROM schedules")
    app.store.db.commit()
    return app, srv, clock


async def _gate_and_approve(app):
    """One schedule created the way the product creates one: through a
    card, answered.

    BOUNDED, EVERY STEP (12-21). A card nobody answers parks its caller for
    the card's own 600s, so a fixture that waits on one turns a wrong answer
    into a hang that takes the whole file with it. Every wait here has a
    deadline of its own and says which step timed out."""
    turn = asyncio.ensure_future(app.schedule_gated(WHEN, JOB, 7))
    for _ in range(250):
        if app.pending_approvals:
            break
        if turn.done():
            return f"no card: {turn.result()!r}"
        await asyncio.sleep(0.02)
    if not app.pending_approvals:
        raise AssertionError(f"no card was raised for the first gate: "
                             f"{await asyncio.wait_for(turn, 5)}")
    rid = next(iter(app.pending_approvals))
    # NOT wrapped in wait_for: the tap's own path awaits the card's waiter,
    # and cancelling it from outside leaves the card half-answered
    await app.handle({"callback_id": "cb1", "data": f"ap:{rid}",
                      "message_id": 99})
    return await asyncio.wait_for(turn, timeout=10)


def _cards(app):
    return [b for k, b in app.tg.sent
            if k == "text" and "Okay to run this?" in b]


async def _gate_answered(app, when, text):
    """Run one gate to completion, answering the card it raises.

    Bounded at every step for the reason _gate_and_approve states: a card
    nobody answers parks its caller for the card's own 600s."""
    turn = asyncio.ensure_future(app.schedule_gated(when, text, 7))
    for _ in range(250):
        if app.pending_approvals:
            break
        if turn.done():
            return turn.result()
        await asyncio.sleep(0.02)
    if app.pending_approvals:
        rid = sorted(app.pending_approvals)[-1]
        await app.handle({"callback_id": "cb2", "data": f"ap:{rid}",
                          "message_id": 100})
    return await asyncio.wait_for(turn, timeout=10)


def test_a_cadence_that_cannot_be_used_does_not_raise(tmp_path, monkeypatch):
    """A "when" that read fine and cannot be used names no existing job.

    Red before the fix: `_job_already_exists` called `_parse_when` without
    catching `_WhenError`, so the gate raised out of a check that only
    answers "is this job already there" (#498).
    """
    app, srv, _clock = _boot(tmp_path, monkeypatch)

    async def go():
        await _gate_and_approve(app)
        # the phrase, and the reason it is the phrase: 09:00 has passed at
        # the clock this file runs on, so it parses and cannot be used
        assert app._job_already_exists("today at 9am", JOB) is None

        out = await _gate_answered(app, "today at 9am", "call the bank")
        assert out.startswith("error:"), out
        assert "passed" in out, out
        rows = app.store.db.execute(
            "SELECT id, text FROM schedules").fetchall()
        assert len(rows) == 1, [dict(r) for r in rows]

        # AND THE GUARD STILL GUARDS: a cadence that does parse, for the job
        # that is already there, is still refused - so the fix cannot have
        # been made by making the helper answer None for everything
        again = await asyncio.wait_for(app.schedule_gated(WHEN, JOB, 7),
                                       timeout=5)
        assert again.startswith("already scheduled #1"), again

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_a_second_gate_for_the_same_job_asks_nothing(tmp_path, monkeypatch):
    """The same request twice is one job and no second card.

    Red before the fix: the second gate raises a second card for a job that
    already exists, and approving it only moves the row he already has.
    """
    app, srv, _clock = _boot(tmp_path, monkeypatch)

    async def go():
        first = await _gate_and_approve(app)
        assert first.startswith("scheduled"), first
        assert len(_cards(app)) == 1, _cards(app)

        # BOUNDED: with no guard this parks on a card nobody answers, and a
        # hang here would read as the suite's fault rather than this one's
        second = await asyncio.wait_for(
            app.schedule_gated(WHEN, JOB, 7), timeout=5)
        assert second.startswith("already scheduled #1"), second
        assert len(_cards(app)) == 1, (
            "a second card was raised for a job that already exists: "
            f"{_cards(app)[1:]}")
        assert not app.pending_approvals, app.pending_approvals
        rows = app.store.db.execute(
            "SELECT id, text, cron FROM schedules").fetchall()
        assert len(rows) == 1, [dict(r) for r in rows]
        assert any(ev == "schedule_gate_already" for ev, _k in app.traces), \
            [ev for ev, _k in app.traces]

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_the_flush_does_not_release_a_card_for_a_job_that_fired(
        tmp_path, monkeypatch):
    """At the window end the held card is dropped, not delivered.

    The state the live round reached: the job exists and has fired, and the
    card that asks about it is still in the held queue.
    """
    app, srv, _clock = _boot(tmp_path, monkeypatch)

    async def go():
        await _gate_and_approve(app)
        sent_before = len(app.tg.sent)
        app.store.held_add(CARD_BODY, kind="task")
        app.store.held_add("The tank is at half.", kind="task")
        _clock.at = _at(16, 0, 0).timestamp()
        assert await app._flush_held() is True

        after = [str(b) for _k, b in app.tg.sent[sent_before:]]
        assert not any("Okay to run this?" in b for b in after), after
        assert any("The tank is at half." in b for b in after), after
        assert app.store.held_all() == [], app.store.held_all()
        assert any(ev == "quiet_held_dropped_done" for ev, _k in app.traces)

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_the_carry_line_does_not_count_a_card_for_a_job_that_exists(
        tmp_path, monkeypatch):
    """A list of decisions he can make never lists one already taken."""
    app, srv, _clock = _boot(tmp_path, monkeypatch)

    async def go():
        await _gate_and_approve(app)
        app.pending_approvals[10 ** 9 + 1] = {
            "summary": "schedule: every day at 15:59 -> say good night",
            "card": {"id": "ap-x", "text": CARD_BODY},
            "granted": False, "answered": False}
        from stick import brief
        text = brief.build(app)
        assert "approval" not in text.lower(), text
        assert "Waiting on you" not in text, text

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_the_guard_broken_brings_the_card_back(tmp_path, monkeypatch):
    """The red, in its own shape: with the judgement disabled the card is
    delivered at the window end and counted, which is #494 verbatim."""
    app, srv, _clock = _boot(tmp_path, monkeypatch)

    async def go():
        await _gate_and_approve(app)
        app._job_already_exists = lambda when, text: None
        sent_before = len(app.tg.sent)
        app.store.held_add(CARD_BODY, kind="task")
        app.pending_approvals[10 ** 9 + 2] = {
            "summary": "schedule: every day at 15:59 -> say good night",
            "card": {"id": "ap-y", "text": CARD_BODY},
            "granted": False, "answered": False}
        _clock.at = _at(16, 0, 0).timestamp()
        await app._flush_held()
        after = [str(b) for _k, b in app.tg.sent[sent_before:]]
        assert any("Okay to run this?" in b for b in after), after
        from stick import brief
        text = brief.build(app)
        assert "1 approval waiting on you" in text, text

    try:
        asyncio.run(go())
    finally:
        srv.stop()
