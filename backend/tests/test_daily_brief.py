"""The daily brief: real rows only, empty sections left out, nothing when
there is nothing to say, one short message, capped.
"""
import asyncio
from datetime import datetime

from stick import brief
from test_core import make_app

TZ = None


def _app(tmp_path, monkeypatch, hour=8, minute=0):
    global TZ
    app, srv = make_app(tmp_path, {"front": [{"content": "Noted."}]})
    TZ = app._local_now().tzinfo

    def clock(ts=None):
        return datetime(2026, 12, 16, hour, minute, tzinfo=TZ)
    monkeypatch.setattr(app, "_local_now", clock, raising=False)
    return app, srv


def _at(app, monkeypatch, hour, minute=0):
    def clock(ts=None):
        return datetime(2026, 12, 16, hour, minute, tzinfo=TZ)
    monkeypatch.setattr(app, "_local_now", clock, raising=False)


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=30))


def _texts(app):
    return [t for k, t in app.tg.sent if k == "text"]


def _seed(app, now_ts):
    rid = app.store.task_create("compare 3 shops for the flight", "brief")
    app.store.db.execute("UPDATE tasks SET status='running' WHERE id=?", (rid,))
    app.store.db.commit()
    app.store.reminder_add(now_ts + 3600, "call Suresh")
    app.store.held_add("Watch fired: the rate page changed", None, "watch")
    tid = app.store.task_create("check the fare on the airline site", "brief")
    app.store.task_finish(tid, "failed", "site refused the connection", [])


def test_a_heavy_day_brief_carries_real_rows(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    _seed(app, datetime(2026, 12, 16, 8, 0, tzinfo=TZ).timestamp())
    got = brief.build(app)
    assert "Carrying:" in got and "compare 3 shops for the flight" in got
    assert "Today:" in got and "call Suresh" in got
    assert "Held overnight:" in got and "rate page changed" in got
    assert "Needs a decision:" in got and "check the fare" in got
    assert "say retry or drop" in got
    srv.stop()


def test_an_empty_day_sends_nothing(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    assert brief.build(app) == ""
    assert _run(app._send_brief()) is False
    assert _texts(app) == []                 # nothing to say, nothing sent
    assert app.store.kv_get("brief_last")    # marked so it does not retry
    srv.stop()


def test_the_brief_fires_once_a_day(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    _seed(app, datetime(2026, 12, 16, 8, 0, tzinfo=TZ).timestamp())
    assert app._brief_due() is True
    _run(app._send_brief())
    assert len(_texts(app)) == 1
    assert app._brief_due() is False
    _at(app, monkeypatch, 20)
    assert app._brief_due() is False         # not again that day
    srv.stop()


def test_a_brief_inside_quiet_hours_waits_for_morning(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch, hour=3)
    app.cfg.brief_hour, app.cfg.brief_minute = 3, 0
    assert app._brief_due() is False         # 03:00 is inside 23-7
    _at(app, monkeypatch, 7)
    assert app._brief_due() is True          # where quiet hours end
    srv.stop()


def test_one_word_turns_it_off_and_on(tmp_path, monkeypatch):
    """The toggle, with the hour pinned.

    `_brief_due` is deliberately False inside quiet hours, so a bare call makes
    this test red at night and green in the afternoon on the same code - it was
    read as a product bug at 3am (12-17). The time is pinned to an afternoon
    moment rather than the brief being switched off, so the real path still
    runs; test_a_brief_inside_quiet_hours_waits_for_morning covers the night
    behaviour on purpose.
    """
    import datetime

    app, srv = _app(tmp_path, monkeypatch)
    # past its hour and outside quiet hours: the moment the brief is due
    due_at = datetime.datetime.combine(app._local_now().date(),
                                       datetime.time(15, 0)).timestamp()

    ids = iter(range(91, 99))

    async def say(text):
        # A FRESH MESSAGE ID PER MESSAGE (12-17): the app skips a message id it
        # has already seen, so sending both commands as 91 meant the second was
        # dropped as a replay and the toggle never happened - a second reason
        # this test was red, independent of the hour.
        await app.handle({"text": text, "message_id": next(ids)})
        await asyncio.sleep(0.2)
    # F (12-21): "brief off" and "brief on" are the phrase table's own
    # entries; a TIME has no phrase, so 9:30 stays on the kept handler.
    _run(say("brief off"))
    assert app.store.kv_get("brief_on") == "0"
    assert app._brief_due(now=due_at) is False
    _run(say("brief on"))
    assert app._brief_due(now=due_at) is True
    _run(app._command("/brief 9:30", {"message_id": next(ids)}))
    assert (app.cfg.brief_hour, app.cfg.brief_minute) == (9, 30)
    assert any("Daily brief" in t for t in _texts(app))
    srv.stop()


def test_a_heavy_day_is_one_short_message(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    for i in range(30):
        rid = app.store.task_create(f"job number {i} that is still running", "b")
        app.store.db.execute("UPDATE tasks SET status='running' WHERE id=?",
                             (rid,))
    app.store.db.commit()
    got = brief.build(app)
    assert len(got) <= brief.CAP
    assert "more line" in got
    _run(app._send_brief())
    assert len(_texts(app)) == 1
    srv.stop()
