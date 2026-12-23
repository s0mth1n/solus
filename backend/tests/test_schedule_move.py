"""Moving a scheduled job to a new time from chat.

"move the water filter check to 7am" is the sentence he will actually say.
The property: an edit goes through the SAME refusal path as a create, so a
time that has passed, a phrase nothing can read, a job that does not exist
and a cadence all come back with the reason - and the store is unchanged
unless the move happened. A reply that says nothing, or that names the old
time, is the store and the words disagreeing.
"""
import asyncio
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402

from clockpin import next_daily, pin_both, sides, when_str  # noqa: E402
from stick import tools  # noqa: E402
from stick.store import Store  # noqa: E402
from tests.test_cron_manage import bare_agent  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
WED_6PM = datetime(2026, 12, 16, 18, 0, tzinfo=IST)


def _setup(tmp_path, text="check the water filter", now=WED_6PM):
    st = Store(str(tmp_path / "s"))
    a = bare_agent(st)
    a.cfg.timezone = "Asia/Kolkata"
    a._local_now = lambda ts=None: now
    sid = st.schedule_add(3600, WED_6PM.timestamp() + 3600, text,
                          creator="owner")
    return a, st, sid


def _move(a, st, **args):
    return asyncio.run(tools.run_tool("manage_schedule", args,
                                      tools.ToolContext(a.cfg, st), app=a))


@pytest.mark.parametrize("now", sides(datetime(2026, 12, 16, tzinfo=IST), 7),
                         ids=["7am-ahead", "7am-past"])
def test_moving_a_job_names_it_and_its_new_fire(tmp_path, now):
    # BOTH SIDES OF THE HOUR (12-17): the expectation is derived from the
    # pinned moment, so 7am means the next 7am whether the test runs before
    # or after it. A literal date here was true only on the day it was
    # written, and went red at 07:00 on every day after.
    a, st, sid = _setup(tmp_path, now=now)
    want = next_daily(now, 7)
    out = _move(a, st, action="move", query="water filter", when="7am")
    assert out == (f'moved "check the water filter" to {when_str(want)}; '
                   "that is its next fire."), out
    assert datetime.fromtimestamp(st.schedule_get(sid)["next_due"], IST) == want


def test_a_passed_time_is_refused_and_nothing_moves(tmp_path):
    a, st, sid = _setup(tmp_path)
    before = st.schedule_get(sid)["next_due"]
    out = _move(a, st, action="move", query="water filter",
                when="today at 5pm")
    assert out == "error: 5pm today has passed - did you mean tomorrow?", out
    assert st.schedule_get(sid)["next_due"] == before


def test_an_unreadable_time_is_refused_and_nothing_moves(tmp_path):
    a, st, sid = _setup(tmp_path)
    before = st.schedule_get(sid)["next_due"]
    out = _move(a, st, action="move", query="water filter", when="blursday")
    assert out.startswith("error: could not read the time"), out
    assert st.schedule_get(sid)["next_due"] == before


def test_a_job_that_does_not_exist_says_so(tmp_path):
    a, st, sid = _setup(tmp_path)
    before = st.schedule_get(sid)["next_due"]
    out = _move(a, st, action="move", query="the dentist one", when="7am")
    assert out == 'no schedule matches "the dentist one"', out
    assert st.schedule_get(sid)["next_due"] == before


def test_a_cadence_on_move_is_a_change_not_a_refusal(tmp_path):
    """It used to refuse - "that is a cadence, not a new time... delete it
    and create the new one" - and delete-and-recreate is two steps the model
    could half-do, which is how "make it every 3 hours" ended with two jobs.
    The repeat is edited where it lives (main 12-17): one row, same id, and
    the reply names both cadences."""
    a, st, sid = _setup(tmp_path)
    out = _move(a, st, action="move", query="water filter",
                when="every 2 hours")
    rows = st.db.execute(
        "SELECT id, every_seconds FROM schedules WHERE active=1").fetchall()
    assert len(rows) == 1 and rows[0]["id"] == sid, [dict(r) for r in rows]
    assert rows[0]["every_seconds"] == 7200
    assert out.startswith("changed") and "every 2 hours" in out, out


def test_no_time_given_asks_rather_than_picking_one(tmp_path):
    a, st, sid = _setup(tmp_path)
    before = st.schedule_get(sid)["next_due"]
    out = _move(a, st, action="move", query="water filter")
    assert out.startswith("error: no new time given"), out
    assert st.schedule_get(sid)["next_due"] == before


@pytest.mark.parametrize("now", sides(datetime(2026, 12, 16, tzinfo=IST), 7),
                         ids=["7am-ahead", "7am-past"])
def test_moving_a_paused_job_says_it_is_still_paused(tmp_path, now):
    a, st, sid = _setup(tmp_path, now=now)
    want = next_daily(now, 7)
    st.schedule_set_active(sid, False)
    out = _move(a, st, action="move", query="water filter", when="7am")
    assert out == (f'moved "check the water filter" to {when_str(want)}; it '
                   "is paused, so that is the time it fires when you resume "
                   "it."), out
    row = st.schedule_get(sid)
    assert row["active"] == 0
    assert datetime.fromtimestamp(row["next_due"], IST) == want


def test_a_worker_cannot_move_a_job(tmp_path):
    a, st, sid = _setup(tmp_path)
    before = st.schedule_get(sid)["next_due"]
    ctx = tools.ToolContext(a.cfg, st)
    ctx.task_id = 4
    ctx.is_worker = True
    out = asyncio.run(tools.run_tool(
        "manage_schedule", {"action": "move", "query": "water filter",
                            "when": "7am"}, ctx, app=a))
    assert out.startswith("error: manage_schedule is not a tool a worker"), out
    assert st.schedule_get(sid)["next_due"] == before


@pytest.mark.parametrize("now", sides(datetime(2026, 12, 16, tzinfo=IST), 7),
                         ids=["7am-ahead", "7am-past"])
def test_the_real_sentence_moves_the_job_end_to_end(tmp_path, now, monkeypatch):
    """The sentence he will actually say, through the front door: the model
    asks for the move, the front runs the tool, and the job's fire is the
    new time."""
    from test_core import make_app, run

    step = [{"tool_calls": [("manage_schedule",
                             {"action": "move", "query": "water filter",
                              "when": "7am"})]},
            {"content": "Moved it."}]
    app, srv = make_app(tmp_path, {"front": list(step),
                                   "worker": list(step)})
    app.cfg.timezone = "Asia/Kolkata"
    # THE FRONT DOOR READS ITS OWN CLOCK (12-17): this test drove the real
    # one, so "7am" meant tomorrow whenever the suite ran after 07:00 and the
    # assertion below expected today. Pinned on both sides now.
    pin_both(monkeypatch, app, now)
    want = next_daily(now, 7)
    sid = app.store.schedule_add(3600, WED_6PM.timestamp() + 3600,
                                 "check the water filter", creator="owner")

    async def go():
        await app.handle({"text": "move the water filter check to 7am",
                          "message_id": 1})
        for _ in range(200):
            if app.store.schedule_get(sid)["next_due"] != \
                    WED_6PM.timestamp() + 3600:
                break
            await asyncio.sleep(0.05)

    try:
        run(go())
    finally:
        srv.stop()
    row = app.store.schedule_get(sid)
    assert datetime.fromtimestamp(row["next_due"], IST) == want, row


def test_the_move_reads_the_app_clock_not_the_wall_clock(tmp_path):
    """_parse_when defaults to time.time(), so an edit used to resolve
    against the process clock while every other schedule path hands in the
    app's clock. Fixed by passing now=app._local_now(): here the app's clock
    is a day far from the real one, and "today at 5pm" is judged on the
    app's day, where 5pm has gone - the wall clock would call it future and
    move the job.

    The far date is what makes this hour-proof: no real hour makes the two
    clocks agree about "today"."""
    a, st, sid = _setup(tmp_path)
    a._local_now = lambda ts=None: datetime(2030, 1, 15, 18, 0, tzinfo=IST)
    before = st.schedule_get(sid)["next_due"]
    out = _move(a, st, action="move", query="water filter",
                when="today at 5pm")
    assert out == "error: 5pm today has passed - did you mean tomorrow?", out
    assert st.schedule_get(sid)["next_due"] == before
