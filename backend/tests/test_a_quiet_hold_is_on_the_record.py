"""A job held for quiet hours is on the record, and he is told (#286).

The owner decided the policy on 12-21: a fire at a time HE chose runs at
that time, quiet hours or not - quiet hours exist to stop us interrupting
him, not to overrule him. A fire at a time WE chose is held, the hold is
written on the run history, and the sentence about it is owed until the
window ends rather than said inside it.

The defect these tests pin: the hold wrote `next_due` and nothing else. No
run row, no status, no trace, no line - so from his side a held job and a
dropped one looked the same, and the fire at the quiet end carried "late
(missed 04:57, ran late)", a record blaming lateness for a decision we made.

Whose time it was is `schedules.time_from` ('owner' or 'model'), written at
creation, and never `creator`: `creator` says who made the row and already
drives `full_tools`.
"""
import asyncio
import time
from datetime import datetime, timedelta, timezone

from solus.agent import _TURN_TEXT
from test_core import make_app

IST = timezone(timedelta(hours=5, minutes=30))
QUIET = (23, 7)


class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at


def _boot(tmp_path, monkeypatch, at, fresh=True):
    """The app on the fake clock, quiet hours 23:00-07:00."""
    clock = Clock(at.timestamp())
    monkeypatch.setattr(time, "time", clock)
    app, srv = make_app(tmp_path, {"front": [{"content": "done"}],
                                   "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    app.cfg.quiet_start, app.cfg.quiet_end = QUIET
    app._local_now = lambda ts=None: datetime.fromtimestamp(
        ts if ts is not None else clock.at, IST)
    app.traces = []
    app.trace = lambda ev, **kw: app.traces.append((ev, kw))
    app._stopping = False
    app._schedule_runs = set()

    async def no_task(*a, **k):
        # (0, False): the run starts nothing it would have to wait for, so
        # the row's own status is the late note the loop computed
        return (0, False)
    app._delegate_fresh = no_task
    if fresh:
        app.store.db.execute("DELETE FROM schedules")
        app.store.db.commit()
    return app, srv, clock


async def _tick(app):
    """One pass of the real scheduler, then a moment for the run it started
    to finish: a fire's row is `running` until the run writes its status."""
    app._stopping = False
    t = asyncio.create_task(app._schedule_loop())
    for _ in range(40):
        await asyncio.sleep(0.03)
    app._stopping = True
    t.cancel()
    try:
        await t
    except asyncio.CancelledError:
        pass
    for _ in range(30):
        await asyncio.sleep(0.02)
    pend = [t for t in list(getattr(app, "_handling", set())) if not t.done()]
    if pend:
        await asyncio.wait(pend, timeout=10)


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _quiet_said(app):
    return [b for b in _said(app) if "quiet hours" in b.lower()]


def _at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=IST)


def _add(app, due, text, cron=None, every=None, time_from="model"):
    """A schedule row, with the column where the build has it.

    The fallback is for the RED run: before the fix there is no `time_from`
    column, so the row is whatever the default was then. It keeps the red
    about the behaviour rather than about a keyword the old build rejects.
    """
    try:
        return app.store.schedule_add(every, due, text, cron=cron,
                                      time_from=time_from)
    except TypeError:
        return app.store.schedule_add(every, due, text, cron=cron)


def _night_job(app, time_from="model"):
    """A daily 23:30 job, due at 23:30 on the 17th."""
    return _add(app, _at(17, 23, 30).timestamp(), "check the tank",
                cron="30 23 * * *", time_from=time_from)


def test_a_held_fire_is_on_the_record(tmp_path, monkeypatch):
    """The hold is a row and a status, not a moved `next_due`.

    Fails before the fix: no run row, `last_status` NULL, no trace.
    """
    app, srv, _clock = _boot(tmp_path, monkeypatch, _at(17, 23, 31))

    async def go():
        sid = _night_job(app)
        await _tick(app)
        row = app.store.schedule_get(sid)
        runs = app.store.schedule_runs(sid, 5)
        assert runs, "no run row: the hold is nowhere he can see it"
        assert runs[0]["status"] == "held for quiet hours until 07:00", runs
        assert row["last_status"] == "held for quiet hours until 07:00", \
            row["last_status"]
        assert datetime.fromtimestamp(row["next_due"], IST) == _at(18, 7), \
            row["next_due"]
        held = [kw for ev, kw in app.traces if ev == "schedule_held_quiet"]
        assert len(held) == 1, app.traces
        assert held[0]["slot"] == "23:30", held[0]
        assert held[0]["held_to"] == "07:00", held[0]
        assert held[0]["window"] == "23:00-07:00", held[0]

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_the_hold_is_said_once_after_the_window(tmp_path, monkeypatch):
    """Owed at the hold, said after the window, once - and not at 3am.

    Fails before the fix: nothing is written, so nothing is ever said.
    """
    app, srv, clock = _boot(tmp_path, monkeypatch, _at(17, 23, 31))

    async def go():
        _night_job(app)
        await _tick(app)                       # the hold, inside the window
        assert _quiet_said(app) == [], (
            "the sentence was said inside the window it is about: "
            f"{_quiet_said(app)}")
        owed = [n for n in app.store.skip_notices()
                if n.get("state") == "pending"]
        assert len(owed) == 1, app.store.skip_notices()

        clock.at = _at(18, 7, 5).timestamp()   # the window has ended
        await _tick(app)
        said = _quiet_said(app)
        assert len(said) == 1, said
        assert "23:30" in said[0] and "check the tank" in said[0], said[0]
        assert "07:00" in said[0], said[0]

        await _tick(app)                       # and it stays said once
        assert len(_quiet_said(app)) == 1, _quiet_said(app)

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_the_hold_is_said_once_across_a_restart(tmp_path, monkeypatch):
    """A restart between the hold and the window's end loses nothing."""
    app, srv, _clock = _boot(tmp_path, monkeypatch, _at(17, 23, 31))

    async def hold():
        _night_job(app)
        await _tick(app)
        assert _quiet_said(app) == [], _quiet_said(app)
        assert [n for n in app.store.skip_notices()
                if n.get("state") == "pending"], app.store.skip_notices()

    try:
        asyncio.run(hold())
    finally:
        srv.stop()

    app2, srv2, _clock2 = _boot(tmp_path, monkeypatch, _at(18, 7, 5),
                                fresh=False)

    async def after():
        await _tick(app2)
        said = _quiet_said(app2)
        assert len(said) == 1, said
        assert "quiet hours" in said[0].lower(), said[0]

    try:
        asyncio.run(after())
    finally:
        srv2.stop()


def test_the_held_fire_still_runs_once_that_day(tmp_path, monkeypatch):
    """The control: the new writes do not disturb the spent-slot rule.

    Green before the fix as well; it is here so a hold that starts firing
    twice on the day it lands is caught by the same file.
    """
    app, srv, clock = _boot(tmp_path, monkeypatch, _at(17, 23, 31))

    async def go():
        sid = _night_job(app)
        await _tick(app)                       # held to 07:00 on the 18th
        clock.at = _at(18, 7, 0).timestamp()
        await _tick(app)                       # it runs, once
        day = [r for r in app.store.schedule_runs(sid, 20)
               if datetime.fromtimestamp(r["ts"], IST).date()
               == _at(18, 0).date()]
        assert len(day) == 1, day
        nxt = datetime.fromtimestamp(
            app.store.schedule_get(sid)["next_due"], IST)
        assert nxt > _at(18, 7), (
            f"the next fire is {nxt}, still on the day the held run "
            "happened: that day gets two runs")

        clock.at = _at(18, 23, 31).timestamp()
        await _tick(app)                       # and the evening adds nothing
        day = [r for r in app.store.schedule_runs(sid, 20)
               if datetime.fromtimestamp(r["ts"], IST).date()
               == _at(18, 0).date()]
        assert len(day) == 1, day

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_the_record_names_the_policy_that_ran(tmp_path, monkeypatch):
    """Held, ran at the quiet end, skipped: each row says which it was.

    The held fire's own run used to read "late (missed 23:30, ran late)" -
    lateness named, the window that caused it not.
    """
    app, srv, clock = _boot(tmp_path, monkeypatch, _at(17, 23, 31))

    async def go():
        held = _night_job(app)
        his = _add(app, _at(17, 23, 45).timestamp(), "say good morning",
                   cron="45 23 * * *", time_from="owner")
        # a slot two days old is beyond the catch-up window: skipped, not run
        skipped = _add(app, (clock.at - 2 * 86400), "water the plants",
                       every=3600)

        await _tick(app)
        held_runs = app.store.schedule_runs(held, 5)
        assert held_runs[0]["status"].startswith("held for quiet hours"), \
            held_runs
        assert app.store.schedule_get(his)["last_status"] != \
            "held for quiet hours until 07:00", (
            "a job whose time he chose was held anyway: "
            f"{app.store.schedule_get(his)['last_status']}")
        skip_runs = app.store.schedule_runs(skipped, 5)
        assert any("missed" in r["status"] for r in skip_runs), skip_runs

        clock.at = _at(18, 7, 0).timestamp()
        await _tick(app)
        ran = app.store.schedule_runs(held, 5)[0]
        assert ran["status"].startswith("held for quiet hours"), ran
        assert "ran then" in ran["status"], ran
        assert "late" not in ran["status"].lower(), (
            f"the held fire still blames lateness: {ran['status']}")

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_time_from_is_written_at_creation(tmp_path, monkeypatch):
    """His message writes 'owner' only when it names the time.

    The owner corrected the discriminator on 12-21: asking for a schedule is
    not naming a time. `_owner_asked_schedule` is true for "every morning,
    check my mail", and a row that reads 'owner' from a daypart fires at 3am
    on an hour we picked. So an explicit clock time or an explicit interval
    makes the time his; a daypart leaves the hour to us.
    """
    app, srv, _clock = _boot(tmp_path, monkeypatch, _at(17, 9, 5))

    async def approve(*a, **k):
        # "check my mail" is an outward action, so those cases take the card
        # path as well; the card is not what this test is about, and a real
        # one would park waiting for a tap that never comes.
        return True
    app._ask_request = approve
    cases = [
        # (his message, the when the model passes, the job, expected)
        ("every morning check my mail and tell me", "every day at 08:00",
         "check my mail and tell me", "model"),
        ("every night check my mail and tell me", "every day at 22:00",
         "check my mail", "model"),
        ("every morning, check the listings", "every day at 08:00",
         "check the listings", "model"),
        ("every day at 04:57 say good morning", "every day at 04:57",
         "say good morning", "owner"),
        ("remind me at 5:40 pm to stretch", "at 5:40 pm", "stretch", "owner"),
    ]

    async def go():
        for turn, when, text, want in cases:
            token = _TURN_TEXT.set(turn)
            try:
                out = await app.schedule_gated(when, text, None)
            finally:
                _TURN_TEXT.reset(token)
            assert str(out).startswith("scheduled"), (turn, out)
            sid = int(str(out).split("#")[1].split()[0])
            got = app.store.schedule_get(sid)["time_from"]
            assert got == want, f"{turn!r} wrote time_from={got}, want {want}"

        # a row nothing asked for keeps the safe direction: held
        plain = _add(app, _at(18, 4, 57).timestamp(), "check the tank level",
                     cron="57 4 * * *")
        assert app.store.schedule_get(plain)["time_from"] == "model", \
            app.store.schedule_get(plain)["time_from"]

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_a_job_moved_into_quiet_hours_fires_at_the_new_time(tmp_path,
                                                            monkeypatch):
    """A move is HIM choosing the time, so the row becomes his and fires.

    The move door said "that is inside your quiet hours, so it starts at
    07:00" and left the column alone: the same defect with an extra step,
    on the one path where he typed the new time himself.
    """
    app, srv, clock = _boot(tmp_path, monkeypatch, _at(17, 9, 5))

    async def go():
        from solus import tools as T
        sid = _add(app, _at(17, 7, 30).timestamp(), "check the tank",
                   cron="30 7 * * *")
        ctx = T.ToolContext(app.cfg, app.store)
        token = _TURN_TEXT.set("move it to 23:45")
        try:
            out = T._schedule_move({"when": "23:45"}, ctx, "check the tank",
                                   app.store.schedule_get(sid), app=app)
        finally:
            _TURN_TEXT.reset(token)
        assert out.startswith("moved"), out
        assert "quiet" not in out.lower(), out
        after = app.store.schedule_get(sid)
        assert after["time_from"] == "owner", after["time_from"]
        assert datetime.fromtimestamp(after["next_due"], IST) == \
            _at(17, 23, 45), after["next_due"]

        clock.at = _at(17, 23, 46).timestamp()   # inside quiet hours
        await _tick(app)
        ran = app.store.schedule_get(sid)
        assert "held" not in (ran["last_status"] or ""), ran["last_status"]
        assert app.store.schedule_runs(sid, 5), "the moved job did not run"

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_a_job_created_through_the_app_door_fires_at_its_time(
        tmp_path, monkeypatch):
    """The app door is an explicit owner surface: 04:57 is his 04:57."""
    app, srv, clock = _boot(tmp_path, monkeypatch, _at(17, 9, 5))

    async def go():
        out = app._cron_control(
            'cron_create:{"when": "every day at 04:57", '
            '"text": "say good morning"}')
        assert out.get("ok"), out
        sid = int(out["job"]["id"])
        assert app.store.schedule_get(sid)["time_from"] == "owner", \
            app.store.schedule_get(sid)["time_from"]

        clock.at = _at(18, 4, 58).timestamp()    # inside quiet hours
        await _tick(app)
        ran = app.store.schedule_get(sid)
        assert "held" not in (ran["last_status"] or ""), ran["last_status"]
        assert app.store.schedule_runs(sid, 5), (
            "the app-created job did not run at 04:57")

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_a_change_that_names_a_clock_makes_the_time_his(tmp_path,
                                                       monkeypatch):
    """A cadence change carrying a clock is him naming the time.

    The change door kept the row's own `time_from`, so "make it every day at
    8am" on a job we timed left it 'model' and the job held to 07:00 - the
    same defect through a third door. A pure cadence change ("every 6
    hours") names no hour and still leaves the column alone.
    """
    app, srv, clock = _boot(tmp_path, monkeypatch, _at(17, 23, 31))

    async def go():
        from solus import tools as T
        sid = _add(app, _at(18, 4, 57).timestamp(), "say good morning",
                   cron="57 4 * * *")
        assert app.store.schedule_get(sid)["time_from"] == "model"
        ctx = T.ToolContext(app.cfg, app.store)
        token = _TURN_TEXT.set("make it every day at 8am")
        try:
            out = T._schedule_change({"when": "every day at 8am"}, ctx,
                                     "say good morning",
                                     app.store.schedule_get(sid), app=app)
        finally:
            _TURN_TEXT.reset(token)
        assert out.startswith("changed"), out
        after = app.store.schedule_get(sid)
        assert after["time_from"] == "owner", after["time_from"]
        assert datetime.fromtimestamp(after["next_due"], IST) == \
            _at(18, 8), after["next_due"]

        clock.at = _at(18, 8, 1).timestamp()     # inside quiet hours
        await _tick(app)
        ran = app.store.schedule_get(sid)
        assert "held" not in (ran["last_status"] or ""), ran["last_status"]
        assert app.store.schedule_runs(sid, 5), (
            "the changed job did not run at 08:00")

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_a_move_to_a_daypart_leaves_the_row_model(tmp_path, monkeypatch):
    """"move it to the morning" names no hour: the hour in it is ours.

    The move door marked every row `owner`, so the model's own choice of
    hour became his and the fire ran at 3am. The tool asks the turn the
    same question the create path asks, and a daypart answers no.
    """
    app, srv, clock = _boot(tmp_path, monkeypatch, _at(17, 23, 31))

    async def go():
        from solus import tools as T
        sid = _add(app, _at(18, 7, 30).timestamp(), "check the tank",
                   cron="30 7 * * *")
        ctx = T.ToolContext(app.cfg, app.store)
        token = _TURN_TEXT.set("move it to the morning")
        try:
            out = T._schedule_move({"when": "04:57"}, ctx, "check the tank",
                                   app.store.schedule_get(sid), app=app)
        finally:
            _TURN_TEXT.reset(token)
        assert out.startswith("moved"), out
        after = app.store.schedule_get(sid)
        assert after["time_from"] == "model", after["time_from"]

        clock.at = _at(18, 4, 58).timestamp()    # inside quiet hours
        await _tick(app)
        held = app.store.schedule_get(sid)
        assert "held for quiet hours" in (held["last_status"] or ""), \
            held["last_status"]

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_a_move_to_a_clock_makes_it_his(tmp_path, monkeypatch):
    """"move it to 9:30" is him naming the time: the row becomes his."""
    app, srv, clock = _boot(tmp_path, monkeypatch, _at(17, 9, 5))

    async def go():
        from solus import tools as T
        sid = _add(app, _at(17, 7, 30).timestamp(), "check the tank",
                   cron="30 7 * * *")
        ctx = T.ToolContext(app.cfg, app.store)
        token = _TURN_TEXT.set("move it to 9:30")
        try:
            out = T._schedule_move({"when": "9:30"}, ctx, "check the tank",
                                   app.store.schedule_get(sid), app=app)
        finally:
            _TURN_TEXT.reset(token)
        assert out.startswith("moved"), out
        after = app.store.schedule_get(sid)
        assert after["time_from"] == "owner", after["time_from"]
        assert datetime.fromtimestamp(after["next_due"], IST) == \
            _at(17, 9, 30), after["next_due"]

        clock.at = _at(17, 9, 31).timestamp()
        await _tick(app)
        assert app.store.schedule_runs(sid, 5), "the moved job did not run"

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_a_relative_move_makes_it_his(tmp_path, monkeypatch):
    """"an hour later" names when, so the row is his and fires then.

    The relative path returned before the mark, so a job moved by an
    interval he named stayed `model` and held at the quiet end.
    """
    app, srv, clock = _boot(tmp_path, monkeypatch, _at(17, 6, 30))

    async def go():
        from solus import tools as T
        sid = _add(app, _at(17, 7, 30).timestamp(), "check the tank",
                   cron="30 7 * * *")
        ctx = T.ToolContext(app.cfg, app.store)
        token = _TURN_TEXT.set("move it an hour later")
        try:
            out = T._schedule_move({"when": "an hour later"}, ctx,
                                   "check the tank",
                                   app.store.schedule_get(sid), app=app)
        finally:
            _TURN_TEXT.reset(token)
        assert out.startswith("moved"), out
        after = app.store.schedule_get(sid)
        assert after["time_from"] == "owner", after["time_from"]
        assert datetime.fromtimestamp(after["next_due"], IST) == \
            _at(17, 8, 30), after["next_due"]

        clock.at = _at(17, 8, 31).timestamp()
        await _tick(app)
        assert app.store.schedule_runs(sid, 5), "the moved job did not run"

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_a_change_to_an_interval_makes_the_time_his(tmp_path, monkeypatch):
    """"change it to every 6 hours" is him naming when, so the row is his.

    An interval held does not delay one fire, it breaks the spacing he
    chose, so the interval counts at this door the same as a clock does.
    """
    app, srv, clock = _boot(tmp_path, monkeypatch, _at(17, 9, 5))

    async def go():
        from solus import tools as T
        sid = _add(app, _at(17, 10, 0).timestamp(), "check the boiler",
                   every=3600)
        assert app.store.schedule_get(sid)["time_from"] == "model"
        ctx = T.ToolContext(app.cfg, app.store)
        token = _TURN_TEXT.set("change it to every 6 hours")
        try:
            out = T._schedule_change({"when": "every 6 hours"}, ctx,
                                     "check the boiler",
                                     app.store.schedule_get(sid), app=app)
        finally:
            _TURN_TEXT.reset(token)
        assert out.startswith("changed"), out
        assert app.store.schedule_get(sid)["time_from"] == "owner", \
            app.store.schedule_get(sid)["time_from"]

    try:
        asyncio.run(go())
    finally:
        srv.stop()


def test_a_daypart_on_a_door_vetoes_a_relative_phrase_elsewhere(
        tmp_path, monkeypatch):
    """A daypart with no clock leaves the hour ours, whatever else is said.

    The doors have no `_his_words` gate, so before the veto "change it to
    every morning - and the standup is an hour earlier now" marked the row
    his on an "an hour earlier" about something else, and that job then
    fired at a model-chosen hour inside quiet hours. Four cases, one rule.
    """
    app, srv, _clock = _boot(tmp_path, monkeypatch, _at(17, 9, 5))

    async def go():
        from solus import tools as T
        ctx = T.ToolContext(app.cfg, app.store)

        def changed(turn, when, text="check the boiler"):
            sid = _add(app, _at(17, 10, 0).timestamp(), text, every=3600)
            token = _TURN_TEXT.set(turn)
            try:
                out = T._schedule_change({"when": when}, ctx, text,
                                         app.store.schedule_get(sid),
                                         app=app)
            finally:
                _TURN_TEXT.reset(token)
            assert out.startswith("changed"), (turn, out)
            return app.store.schedule_get(sid)["time_from"]

        assert changed("change it to every morning",
                       "every day at 08:00") == "model"
        assert changed("change it to every day at 8am",
                       "every day at 8am") == "owner"
        assert changed("change it to every morning - and the standup is an "
                       "hour earlier now", "every day at 08:00") == "model"
        # and the relative move on its own is still his
        sid = _add(app, _at(17, 10, 0).timestamp(), "check the tank",
                   every=3600)
        token = _TURN_TEXT.set("move it an hour later")
        try:
            out = T._schedule_move({"when": "an hour later"}, ctx,
                                   "check the tank",
                                   app.store.schedule_get(sid), app=app)
        finally:
            _TURN_TEXT.reset(token)
        assert out.startswith("moved"), out
        assert app.store.schedule_get(sid)["time_from"] == "owner", \
            app.store.schedule_get(sid)["time_from"]

    try:
        asyncio.run(go())
    finally:
        srv.stop()
