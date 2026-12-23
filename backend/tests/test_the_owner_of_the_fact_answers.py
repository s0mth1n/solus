"""#369 (with #367): a question of fact is answered by the store that owns
the fact, never by whichever pre-turn lane matched the phrasing.

Before, "what's on tomorrow" printed a reminder under "Tomorrow:" as if it
were the whole day, "what's on my todo list" said "Nothing is set." with a
commitment open, and "when is mom's flight" answered the old day after "her
flight moved to Tuesday". Agenda questions now reach the front turn and its
day_view tool, which reads every source and labels each line; the reminder
lane keeps the words that name what Stick set."""
import asyncio
from datetime import datetime, timedelta

import pytest

from stick import gauth, gcal, secrets
from test_core import make_app, run


def _tool_results(srv):
    out = []
    for body in srv.requests:
        for m in (body.get("messages") or []):
            if (m or {}).get("role") == "tool":
                out.append(str(m.get("content") or ""))
    return out


def _texts(app):
    return [b for k, b in app.tg.sent if k == "text"]


def _app(tmp_path, script):
    app, srv = make_app(tmp_path, script)
    app.cfg.timezone = "Asia/Calcutta"
    return app, srv


def _tomorrow_at(app, hour):
    now = app._local_now()
    t = (now + timedelta(days=1)).replace(hour=hour, minute=0, second=0,
                                          microsecond=0)
    return t.timestamp()


def _day_view_script(day="tomorrow"):
    return {"front": [{"tool_calls": [("day_view", {"day": day})]},
                      {"content": "Here is your day."}], "worker": []}


def _ask(app, text, mid=1):
    run(app.handle({"text": text, "message_id": mid}))


def test_a_calendar_question_is_not_a_reminder_list(tmp_path):
    app, srv = _app(tmp_path, _day_view_script())
    try:
        app.store.reminder_add(_tomorrow_at(app, 9), "call the plumber")
        app.store.commitment_add("send Priya the deck",
                                 due=_tomorrow_at(app, 18))
        _ask(app, "what is on my calendar tomorrow?")
        res = "\n".join(_tool_results(srv))
        assert "Reminders:" in res and "call the plumber" in res, res
        assert "Things you said you would do:" in res, res
        assert "send Priya the deck" in res, res
        assert "No calendar is connected" in res, res
        assert not any(t.startswith("Tomorrow:\n") for t in _texts(app))
    finally:
        srv.stop()


def test_a_todo_question_reads_the_todos(tmp_path):
    app, srv = _app(tmp_path, _day_view_script("today"))
    try:
        app.store.commitment_add("renew the passport",
                                 due=app._local_now().timestamp() + 60)
        app.store.todo_add("buy printer ink")
        _ask(app, "what's on my plate today?")
        said = " ".join(_texts(app))
        assert "Nothing is set." not in said, said
        res = "\n".join(_tool_results(srv))
        assert "renew the passport" in res, res
        assert "buy printer ink" in res, res
    finally:
        srv.stop()


def test_a_reminder_question_still_answers_at_once(tmp_path):
    app, srv = _app(tmp_path, {"front": [{"content": "SHOULD NOT"}],
                               "worker": []})
    try:
        app.store.reminder_add(_tomorrow_at(app, 9), "call the plumber")
        for i, q in enumerate(("what have I got set", "what are my reminders")):
            n = len(srv.requests)
            _ask(app, q, mid=10 + i)
            assert len(srv.requests) == n, q
            assert "call the plumber" in _texts(app)[-1], _texts(app)
    finally:
        srv.stop()


@pytest.mark.parametrize("q", ["what do I have on tomorrow",
                               "what's on tomorrow",
                               "what's my agenda for tomorrow",
                               "do I have any meetings tomorrow"])
def test_the_phrase_shape_does_not_pick_the_source(tmp_path, q):
    app, srv = _app(tmp_path, _day_view_script())
    try:
        app.store.reminder_add(_tomorrow_at(app, 9), "call the plumber")
        _ask(app, q)
        res = "\n".join(_tool_results(srv))
        assert "call the plumber" in res, (q, _texts(app))
    finally:
        srv.stop()


def _memory(app, text):
    """Straight into the memory table, as the evidence runs did: the day lane
    reads that table, and this is about what the lane returns."""
    app.store.db.execute(
        "INSERT INTO memory(kind, text, ts) VALUES ('fact', ?, ?)",
        (text, 1.0))
    app.store.db.commit()


def test_a_move_in_different_words_is_found(tmp_path):
    app, srv = _app(tmp_path, {"front": [{"content": "MODEL"}], "worker": []})
    try:
        _memory(app, "mom's flight is on Monday 21 Dec 2026 at 6pm")
        _memory(app, "her flight moved to Tuesday 22 Dec 2026 at 9pm")
        _ask(app, "when is mom's flight")
        said = " ".join(_texts(app))
        assert "Tuesday 22 Dec 2026 at 9pm" in said, said
        # and with the old row retired
        app.store.db.execute("UPDATE memory SET superseded_by=2 WHERE id=1")
        app.store.db.commit()
        _ask(app, "when is mom's flight", mid=2)
        said = _texts(app)[-1]
        assert "Tuesday 22 Dec 2026 at 9pm" in said, said
    finally:
        srv.stop()


def test_another_owners_flight_is_not_hers(tmp_path):
    app, srv = _app(tmp_path, {"front": [{"content": "MODEL"}], "worker": []})
    try:
        _memory(app, "mom's flight is on Monday 21 Dec 2026 at 6pm")
        _memory(app, "dad's flight moved to Friday 25 Dec 2026 at 7am")
        _ask(app, "when is mom's flight")
        said = " ".join(_texts(app))
        assert "Monday 21 Dec" in said and "Friday" not in said, said
    finally:
        srv.stop()


@pytest.fixture
def connected():
    """A connected Google account, saved into the app's own secret store
    after the app is built (make_app points the store at its data dir)."""
    def connect():
        for name in gauth.NAMES:
            secrets.save(name, "fixture-not-a-real-credential",
                         ["oauth2.googleapis.com"])
        gauth.reset()
        assert gauth.ready()
    yield connect
    gauth.reset()


def test_a_day_the_calendar_holds_is_not_asked_for(tmp_path, connected,
                                                    monkeypatch):
    app, srv = _app(tmp_path, {"front": [
        {"tool_calls": [("calendar_list", {"query": "dentist"})]},
        {"content": "Your dentist appointment is on Thursday at 4 PM."}],
        "worker": []})
    try:
        connected()
        seen = []

        async def cal(method, url, params=None, **kw):
            seen.append(url)
            return {"items": [{"id": "e1", "summary": "Dentist appointment",
                               "start": {"dateTime":
                                         "2026-12-24T16:00:00+05:30"},
                               "end": {"dateTime":
                                       "2026-12-24T17:00:00+05:30"}}]}
        monkeypatch.setattr(gcal.gauth, "call", cal)
        _ask(app, "what day is the dentist appointment")
        said = " ".join(_texts(app))
        assert "Tell me the day" not in said, said
        assert seen, "the calendar was never read"
        assert "Dentist appointment" in "\n".join(_tool_results(srv))
    finally:
        srv.stop()


def test_an_unreadable_calendar_is_named_not_empty(tmp_path, connected,
                                                   monkeypatch):
    app, srv = _app(tmp_path, _day_view_script())
    try:
        connected()

        async def boom(*a, **kw):
            raise RuntimeError("calendar down")
        monkeypatch.setattr(gcal.gauth, "call", boom)
        app.store.reminder_add(_tomorrow_at(app, 9), "call the plumber")
        _ask(app, "what do I have on tomorrow")
        res = "\n".join(_tool_results(srv))
        assert "I couldn't read your calendar just now." in res, res
        assert "call the plumber" in res, res
        assert "Nothing on" not in res, res
    finally:
        srv.stop()


def test_the_day_reads_scheduled_jobs_too(tmp_path):
    app, srv = _app(tmp_path, _day_view_script())
    try:
        app.store.reminder_add(_tomorrow_at(app, 9), "call the bank")
        app.store.schedule_add(None, _tomorrow_at(app, 17), "daily standup",
                               creator="owner")
        _ask(app, "what's on for tomorrow")
        res = "\n".join(_tool_results(srv))
        assert "call the bank" in res and "daily standup" in res, res
        assert "Scheduled jobs:" in res, res
    finally:
        srv.stop()
