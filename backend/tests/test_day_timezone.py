"""His date, not the box's date.

Measured on main 88ffcfab before this row: with his clock at Saturday 19 Dec
2026 00:30 IST (the box on UTC, still Friday 18 Dec), the day fact stored "the
visa appointment is on Saturday 26 Dec 2026" and `_asked_values`, the helper
that checks whether a correction took effect, expected **19 Dec** - the
Saturday after the box's Friday. Two parts of the same lane disagreed about
which Saturday "saturday" meant, and the one that was wrong was the one that
judges whether his correction landed.

The date a correction is checked against is the date the day fact composed
from: `_local_now()`, the configured zone, never `date.today()`.
"""
import contextlib
import datetime as _dt

from test_core import make_app
from solus.agent import Solus  # noqa: F401  (keeps the import path honest)

IST = _dt.timezone(_dt.timedelta(hours=5, minutes=30))


def _app(tmp_path, zone="Asia/Calcutta"):
    app, srv = make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * 4,
                                   "worker": [{"content": "done"}] * 4})
    app.cfg.timezone = zone
    return app, srv


def _pin_his_clock(app, when):
    """His clock at `when`, leaving the process clock where it is: the point
    of the row is that the two can be on different dates."""
    app._local_now = lambda ts=None: when


def _a_saturday_far_from_today():
    """A Saturday at least three weeks from the process date, so the box's
    date and his date are never the same week whatever day the suite runs."""
    today = _dt.date.today()
    return today + _dt.timedelta(days=(5 - today.weekday()) % 7 + 21)


def test_a_correction_is_checked_against_his_date_not_the_boxs(tmp_path):
    app, srv = _app(tmp_path)
    sat = _a_saturday_far_from_today()
    his = _dt.datetime(sat.year, sat.month, sat.day, 0, 30, tzinfo=IST)
    _pin_his_clock(app, his)

    line = app._day_fact("the visa appointment is on saturday")
    srv.stop()
    # today is Saturday for him, so the fact is the Saturday a week out
    assert f"Saturday {(sat + _dt.timedelta(days=7)).day} " in line, line

    vals = app._asked_values("move it to saturday", "")
    got = [v for v in vals if v[0].startswith("saturday")]
    assert got, vals
    assert (sat + _dt.timedelta(days=7)).isoformat() in str(got[0]), (got, sat)


def test_the_prompt_states_the_utc_instant_beside_his_time(tmp_path):
    """nod's shape: his local time AND the UTC instant, both given, so a
    conversion for another city is arithmetic on a value, never recall."""
    from test_core import run
    app, srv = _app(tmp_path)
    his = _dt.datetime(2026, 12, 19, 0, 30, tzinfo=IST)   # 19:00 UTC on the 18th
    _pin_his_clock(app, his)
    # "what's on today" is answered locally now (set_things_asked), so it
    # never reaches a model and there is no system prompt to read. This test
    # is about the sentence in the prompt, so it has to ask something the
    # model answers (main 12-16).
    run(app.handle({"text": "tell me a joke", "message_id": 940}))
    srv.stop()
    system = str((srv.requests[0].get("messages") or [{}])[0].get("content", ""))
    assert "his time is 00:30, which is 2026-12-18 19:00 UTC" in system, \
        system[:400]
    assert "Asia/Calcutta" in system, system[:400]


def _system_of(tmp_path, zone, monkeypatch, host="Etc/UTC"):
    """The system message a real front turn sends, with the box's zone fixed.

    `host=None` leaves the real reading in place, for the tests that are about
    what a box with no zone of its own does."""
    from test_core import run
    import solus.agent as _A
    if host is not None:
        monkeypatch.setattr(_A, "_host_zone", lambda: host)
    app, srv = _app(tmp_path, zone)
    # a message the model answers: "what's on today" is a local query now
    run(app.handle({"text": "tell me a joke", "message_id": 950}))
    srv.stop()
    return str((srv.requests[0].get("messages") or [{}])[0].get("content", ""))


def test_a_zone_that_is_the_boxs_own_is_stated_as_inferred(tmp_path, monkeypatch):
    """First run writes the box's zone into the config (firstrun._host_timezone
    reads /etc/timezone), and a UTC box is a valid IANA zone, so doctor's only
    timezone warning never fires. The prompt has to say the zone was inferred
    and tell the model to ask, or a UTC box answers his dates off UTC for five
    and a half hours every evening and nothing anywhere says so."""
    system = _system_of(tmp_path, "Etc/UTC", monkeypatch)
    assert "Etc/UTC (inferred from the box" in system, system[:600]
    assert "ask him which zone he is in" in system, system[:600]


def test_his_own_zone_carries_no_note(tmp_path, monkeypatch):
    system = _system_of(tmp_path, "Asia/Calcutta", monkeypatch)
    assert "Asia/Calcutta" in system, system[:600]
    assert "inferred from the box" not in system, system[:600]


def test_a_missing_zone_names_the_boxs_and_says_so(tmp_path, monkeypatch):
    """Empty or unreadable: _local_now falls back to the process zone, so the
    prompt has to name the zone that was actually used, not an empty string."""
    system = _system_of(tmp_path, "", monkeypatch)
    assert "Etc/UTC (inferred from the box, none configured" in system, \
        system[:600]
    assert "ask him which zone he is in" in system, system[:600]


def test_a_box_that_states_no_zone_does_not_call_his_zone_inferred(
        tmp_path, monkeypatch):
    """A box that cannot say its zone is not a box in India (main 12-20).

    firstrun._host_timezone falls back to Asia/Calcutta when /etc/timezone is
    missing and TZ is unset - the CI runner, whose ubuntu image has no
    /etc/timezone. Agent._host_zone read that fallback as the box's own
    answer, so a configured Asia/Calcutta matched it and the prompt told the
    model to ask him which zone he is in about the zone he had set: the
    golden capture caught it and only on that box.
    """
    from solus import firstrun
    monkeypatch.setattr(firstrun, "_ZONE_FILE", str(tmp_path / "no-timezone"))
    monkeypatch.delenv("TZ", raising=False)
    system = _system_of(tmp_path, "Asia/Calcutta", monkeypatch, host=None)
    assert "Asia/Calcutta" in system, system[:600]
    assert "inferred from the box" not in system, system[:600]


# ---------- the clock answers are his clock too (03:00 IST) ----------
# 03:00 IST is the hour the box and he are on different dates: 21:30 UTC the
# day before. Every test run in the afternoon passes whatever the code does,
# so the hour is pinned.

@contextlib.contextmanager
def _process_zone(name):
    """The box's own zone, as on the live VPS (UTC), so the process clock and
    his clock are genuinely on different dates. Without this the sandbox runs
    IST and a reverted fix still passes."""
    import os
    import time as _t
    old = os.environ.get("TZ")
    os.environ["TZ"] = name
    _t.tzset()
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        _t.tzset()


def _three_am():
    sat = _a_saturday_far_from_today()
    return _dt.datetime(sat.year, sat.month, sat.day, 3, 0, tzinfo=IST), sat


def test_the_clock_line_is_his_clock_at_three_in_the_morning(tmp_path):
    """Live 12-16: asked at 17:27 IST on a UTC box it said "It's 12:27 on
    Wednesday 16 December 2026" - the right day beside a UTC time. The day
    half came from _local_now; the clock half came from time.localtime."""
    app, srv = _app(tmp_path)
    when, sat = _three_am()
    _pin_his_clock(app, when)
    with _process_zone("UTC"):
        line = app._clock_line()
    srv.stop()
    assert ("03:00" in line) or ("3:00 AM" in line), line
    assert f"{sat.day} {sat.strftime('%B')}" in line, line
    assert "21:30" not in line and "9:30 PM" not in line, line


def test_a_reminder_due_at_three_am_reads_three_am(tmp_path):
    app, srv = _app(tmp_path)
    when, _sat = _three_am()
    _pin_his_clock(app, when)
    with _process_zone("UTC"):
        hm = app._clock_hm(when.timestamp())
    srv.stop()
    assert hm in ("03:00", "3:00 AM"), hm


def test_the_inline_edit_prompt_carries_his_date(tmp_path):
    """The edit prompt told the model "Today is <process date>", so an edit
    that counts from today counted from the box's day."""
    from test_core import run
    app, srv = _app(tmp_path)
    when, _sat = _three_am()
    _pin_his_clock(app, when)
    app.store.add_message("chat", "assistant", "Dear Sir, the visit is on 1 Dec.")
    mid = app.store.db.execute(
        "SELECT max(id) FROM messages WHERE role='assistant'").fetchone()[0]
    with _process_zone("UTC"):
        run(app._edit_inline("move it to next monday", {"message_id": 960},
                             {"path": f"inline:{mid}", "why": "test"}))
    srv.stop()
    prompt = str((srv.requests[0].get("messages") or [{}])[0].get("content", ""))
    assert f"Today is {app._today_str()}" in prompt, prompt[:400]
    assert "Today is " + __import__("time").strftime("%A %d %B %Y") not in prompt, \
        prompt[:400]


def test_the_clock_line_and_the_day_fact_agree_on_the_date(tmp_path):
    """The property, not the helper.

    The clock line once took its date from one clock and its time from
    another. Which helper is wrong is not something a test should have to
    know: what has to hold is that the date the clock line shows is the date
    the day fact counts from, in the same turn. If those two ever drift apart
    again, this is the test that says so, whatever caused it.
    """
    app, srv = _app(tmp_path)
    when, sat = _three_am()          # 03:00 IST, the box still on the day before
    _pin_his_clock(app, when)
    with _process_zone("UTC"):
        line = app._clock_line()
        fact = app._day_fact("the visa appointment is on saturday")
    srv.stop()
    # his date, on a Saturday
    assert f"{sat.day} {sat.strftime('%B')}" in line, line
    # the fact counted from that same date: "saturday" said on a Saturday is
    # the Saturday a week out, never the box's next Saturday
    week = sat + _dt.timedelta(days=7)
    assert f"{week.day} {week.strftime('%b')}" in fact, fact
