"""#155: the messages Solus starts are counted per day and capped when he set
a ceiling.

A ceiling is his preference, never a default: 0 - which is what ships -
means no ceiling at all. Past it a non-urgent message is held for the brief
rather than dropped, and the two things that are never held (an answer he
asked for, a reminder he set) are never capped either.
"""
import asyncio
from datetime import datetime

from test_core import make_app
from solus import settings as _settings


def _app(tmp_path, monkeypatch, day=19, hour=14):
    app, srv = make_app(tmp_path, {"front": [{"content": "Noted."}]})
    _set_clock(app, monkeypatch, day, hour)
    return app, srv


def _set_clock(app, monkeypatch, day, hour=14):
    tz = app._local_now().tzinfo

    def clock(ts=None):
        return datetime(2026, 12, day, hour, 0, tzinfo=tz)
    monkeypatch.setattr(app, "_local_now", clock, raising=False)


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=30))


def _texts(app):
    return [t for k, t in app.tg.sent if k == "text"]


def _cap(app, n):
    app.store.kv_set("unprompted_per_day", str(n))


def test_a_message_past_the_ceiling_waits_for_the_brief(tmp_path,
                                                       monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    _cap(app, 2)
    for i in range(3):
        _run(app._autonomous_say(f"Watch fired: page {i} changed",
                                 kind="watch"))
    assert len(_texts(app)) == 2, _texts(app)        # the ceiling held
    held = app.store.held_all()
    assert [h["kind"] for h in held] == ["capped"], held
    assert "page 2" in held[0]["text"]
    assert app._unprompted_today() == 2
    srv.stop()


def test_no_ceiling_is_the_default(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    assert app._unprompted_cap() == 0
    for i in range(5):
        _run(app._autonomous_say(f"Watch fired: page {i} changed",
                                 kind="watch"))
    assert len(_texts(app)) == 5, _texts(app)
    assert app.store.held_all() == []
    assert app._unprompted_today() == 5
    srv.stop()


def test_the_count_is_his_own_day(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    _cap(app, 2)
    for i in range(2):
        _run(app._autonomous_say(f"Watch fired: one {i}", kind="watch"))
    assert len(_texts(app)) == 2
    _run(app._autonomous_say("Watch fired: over the ceiling", kind="watch"))
    assert len(_texts(app)) == 2                     # held today
    _set_clock(app, monkeypatch, day=20)             # a new day
    assert app._unprompted_today() == 0
    _run(app._autonomous_say("Watch fired: the next morning", kind="watch"))
    assert len(_texts(app)) == 3, _texts(app)
    srv.stop()


def test_an_urgent_message_is_never_capped(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    _cap(app, 1)
    _run(app._autonomous_say("Watch fired: page changed", kind="watch"))
    _run(app._autonomous_say("The payment failed and was declined",
                             kind="money"))
    said = _texts(app)
    assert len(said) == 2, said                      # money is not held
    assert "payment failed" in said[-1]
    srv.stop()


def test_a_reminder_he_set_is_never_capped(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    _cap(app, 1)
    _run(app._autonomous_say("Watch fired: page changed", kind="watch"))
    _run(app._autonomous_say("Reminder: call the plumber", kind="reminder"))
    assert len(_texts(app)) == 2, _texts(app)
    srv.stop()


def test_an_answer_he_asked_for_does_not_spend_the_day(tmp_path, monkeypatch):
    """The ceiling is on what Solus starts. A result that answers his own
    message is his, so it neither counts nor waits - otherwise a long
    conversation would use up the day and a watch fire would be held."""
    app, srv = _app(tmp_path, monkeypatch)
    _cap(app, 1)
    _run(app._autonomous_say("Watch fired: page changed", kind="watch"))
    _run(app._autonomous_say("Here is the answer you asked for",
                             reply_to=7, kind="answer"))
    _run(app._autonomous_say("Here is a second answer", reply_to=8,
                             kind="answer"))
    said = _texts(app)
    assert len(said) == 3, said            # both answers went out
    assert app._unprompted_today() == 1    # and neither spent the day
    srv.stop()


def test_the_brief_delivers_what_the_ceiling_held_once(tmp_path,
                                                      monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    _cap(app, 1)
    _run(app._autonomous_say("Watch fired: the first page", kind="watch"))
    _run(app._autonomous_say("Watch fired: the second page", kind="watch"))
    assert app.store.held_all(), "nothing was held to deliver"
    _run(app._send_brief())
    said = _texts(app)
    assert "over your daily limit" in said[-1], said[-1]
    assert "the second page" in said[-1]
    assert app.store.held_all() == []                # delivered once, not for ever
    srv.stop()


def test_the_ceiling_changes_in_plain_words(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch)
    res = _settings.apply(app.cfg, app.store, "unprompted", "three a day")
    assert res["ok"], res
    assert "3 a day" in res["line"], res["line"]
    assert app._unprompted_cap() == 3
    res = _settings.apply(app.cfg, app.store, "unprompted", "no ceiling")
    assert res["ok"], res
    assert app._unprompted_cap() == 0
    srv.stop()
