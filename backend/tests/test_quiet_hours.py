"""Quiet hours through the real app: what is held, what is not, and what he
reads in the morning. The clock is fake, so a night fits in a test.
"""
import asyncio
import time
from datetime import datetime

from test_core import make_app

TZ = None


def _app(tmp_path, monkeypatch, hour=3):
    global TZ
    app, srv = make_app(tmp_path, {"front": [{"content": "Noted."}]})
    TZ = app._local_now().tzinfo

    def clock(ts=None):
        return datetime(2026, 12, 16, hour, 0, tzinfo=TZ)
    monkeypatch.setattr(app, "_local_now", clock, raising=False)
    return app, srv


def _set_hour(app, monkeypatch, hour):
    def clock(ts=None):
        return datetime(2026, 12, 16, hour, 0, tzinfo=TZ)
    monkeypatch.setattr(app, "_local_now", clock, raising=False)


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=30))


def _texts(app):
    return [t for k, t in app.tg.sent if k == "text"]


def test_a_watch_fire_at_three_am_is_held_then_batched_at_seven(
        tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch, hour=3)
    _run(app._autonomous_say("Watch fired: price changed on example.com",
                             kind="watch"))
    _run(app._autonomous_say("Watch fired: the page came back", kind="watch"))
    assert _texts(app) == []                    # nothing at 3am
    held = app.store.held_all()
    assert [h["kind"] for h in held] == ["watch", "watch"]
    assert held[0]["text"].startswith("Watch fired: price changed")

    _set_hour(app, monkeypatch, 7)
    assert _run(app._flush_held()) is True
    said = _texts(app)
    assert len(said) == 1                       # one batched message, once
    assert "Held while you were asleep (2):" in said[0]
    assert said[0].index("price changed") < said[0].index("came back")
    assert app.store.held_all() == []            # and nothing left behind
    srv.stop()


def test_a_held_line_does_not_leave_a_send_marker_behind(tmp_path,
                                                        monkeypatch):
    """A line held for the morning was never sent, so nothing may say a send
    began for it.

    _deliver_body writes the send marker on its way into the send, and the
    held path marks the row delivered without clearing it. The claim the sweep
    reads is released on the way out, so the marker outlived it and stayed on
    a delivered row - the one non-fault state where the marker says a send
    began and no claim stands beside it.
    """
    app, srv = _app(tmp_path, monkeypatch, hour=3)
    tid = app.store.task_create("Fare check", "check the fare",
                                origin_msg=None)
    app.store.task_finish(tid, "done", "The fare is 420 rupees.", [])
    app.store.db.execute("UPDATE tasks SET finished=? WHERE id=?",
                         (time.time() - 120, tid))
    app.store.db.commit()
    _run(app._deliver({"task_id": tid, "ok": True,
                       "text": "The fare is 420 rupees.", "files": []}))
    assert _texts(app) == []                       # nothing at 3am
    assert [h["text"] for h in app.store.held_all()], "the line was not held"
    assert not app.store.kv_get(f"delivery_sending:{tid}", "")
    assert not app.store.kv_get(f"deliver_started:{tid}", ""), \
        "a held line left a send marker behind"
    srv.stop()


def test_a_reminder_he_set_is_never_held(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch, hour=3)
    _run(app._autonomous_say("Reminder: call Suresh at 3am", kind="reminder"))
    assert len(_texts(app)) == 1                # he asked for that time
    assert app.store.held_all() == []
    srv.stop()


def test_something_urgent_goes_out_and_says_why(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch, hour=3)
    _run(app._autonomous_say("The fare check failed: no answer from the site",
                             kind="failure"))
    said = _texts(app)
    assert len(said) == 1
    assert "failed" in said[0]
    assert "Sent during your quiet hours because" in said[0]
    assert app.store.held_all() == []
    srv.stop()


def test_the_window_is_config_and_his_own_message_does_not_change_it(
        tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch, hour=3)
    assert (app.cfg.quiet_start, app.cfg.quiet_end) == (23, 7)

    async def go():
        await app.handle({"text": "are you there", "message_id": 81})
        await asyncio.sleep(0.3)
    _run(go())
    assert (app.cfg.quiet_start, app.cfg.quiet_end) == (23, 7)
    # and the next thing Stick starts is still held
    _run(app._autonomous_say("Watch fired: changed", kind="watch"))
    assert app.store.held_all(), "his own message must not open the window"
    srv.stop()


def test_held_messages_keep_their_thread(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch, hour=2)
    _run(app._autonomous_say("first", reply_to=11, kind="task"))
    _run(app._autonomous_say("second", reply_to=11, kind="task"))
    _set_hour(app, monkeypatch, 8)
    _run(app._flush_held())
    assert app.tg.sent[-1][0] == "text"
    assert "first" in _texts(app)[-1] and "second" in _texts(app)[-1]
    srv.stop()


def test_a_failed_morning_send_never_drops_them(tmp_path, monkeypatch):
    app, srv = _app(tmp_path, monkeypatch, hour=2)
    _run(app._autonomous_say("held one", kind="task"))
    _set_hour(app, monkeypatch, 8)

    async def boom(text, reply_to=None, buttons=None):
        raise RuntimeError("telegram down")
    monkeypatch.setattr(app, "_say", boom, raising=False)
    try:
        _run(app._flush_held())
    except Exception:
        pass
    assert [h["text"] for h in app.store.held_all()] == ["held one"]
    srv.stop()


def test_a_task_report_at_one_in_the_morning_is_held_then_batched_at_seven(
        tmp_path, monkeypatch):
    """A worker's report is neither urgent nor a reminder he set, so at 01:00
    it is stored and read with the morning batch rather than sent.

    This is the case the four delivery tests used to cover by accident: they
    asserted a delivery and were red at night, and they now run with the window
    off. The hold needs its own test, or nothing pins it.
    """
    app, srv = _app(tmp_path, monkeypatch, hour=1)
    _run(app._autonomous_say("Task finished: the shopping list is written",
                             kind="task"))
    assert _texts(app) == []                     # nothing at 01:00
    held = app.store.held_all()
    assert [h["kind"] for h in held] == ["task"]
    assert held[0]["text"].startswith("Task finished")

    _set_hour(app, monkeypatch, 7)
    assert _run(app._flush_held()) is True
    said = _texts(app)
    assert len(said) == 1                        # one batch, once
    assert "the shopping list is written" in said[0]
    assert app.store.held_all() == []             # and nothing left behind
    srv.stop()


def test_a_task_result_is_held_inside_the_window_and_goes_outside_it(
        tmp_path, monkeypatch):
    """The hold reaches the real delivery path, and only inside the window.

    `_deliver` sends a task result through `_autonomous_say`, which consults
    the window. Nine tests elsewhere pin the window off so their result is not
    held, and a pinned test cannot say whether the hold works: this one is the
    test that keeps it pinned on. Both halves are asserted - held at 03:00
    (the trace event, nothing sent, a row left in the store for the morning)
    and sent at 14:00 - and the hour comes from the same seam the product
    reads, not from the clock on the box.
    """
    app, srv = _app(tmp_path, monkeypatch, hour=3)
    app.cfg.quiet_start, app.cfg.quiet_end = 23, 7
    traces = []
    real_trace = app.trace
    app.trace = lambda ev, **kw: (traces.append(ev), real_trace(ev, **kw))[1]

    tid = app.store.task_create("Notes PDF", "Make a PDF of the notes")
    _run(app._deliver({"task_id": tid, "ok": True,
                       "text": "The PDF is done: three tiers, and the note "
                               "about the annual minimum.", "files": []}))
    assert "quiet_held" in traces            # held by name, not just silently
    assert _texts(app) == []                 # and nothing reached him at 03:00
    assert [h["kind"] for h in app.store.held_all()] == ["task"]

    _set_hour(app, monkeypatch, 14)
    traces.clear()
    tid2 = app.store.task_create("Notes PDF 2", "Make another PDF")
    _run(app._deliver({"task_id": tid2, "ok": True,
                       "text": "The second PDF is done: the same three tiers.",
                       "files": []}))
    said = _texts(app)
    assert len(said) == 1, said
    assert "The second PDF is done" in said[0]
    assert "quiet_held" not in traces        # the window did not touch it
    srv.stop()


def test_a_quiet_path_with_no_clock_says_so():
    """THE WALL CLOCK IS NOT A DEFAULT (main 12-17). quiet.local_hour fell
    back to time.localtime(now or time.time()) - the BOX's hour - so a caller
    with no clock read the real time silently, and a test on that shape
    passed or failed by the hour it ran at. That is the same defect the goals
    window had, and the fallback is what hid it.

    So: no clock and no instant raises, and an explicit instant is a clock of
    its own - it needs a zone, not an app.
    """
    import pytest
    from datetime import datetime as _dt
    from types import SimpleNamespace as NS
    from zoneinfo import ZoneInfo as _ZI
    from stick import quiet as q
    with pytest.raises(q.NoClock):
        q.local_hour(NS())
    three_am = _dt(2026, 12, 17, 3, 0, tzinfo=_ZI("Asia/Calcutta")).timestamp()
    app = NS(cfg=NS(timezone="Asia/Calcutta"))
    assert q.local_hour(app, now=three_am) == 3
    # an app WITH a clock still answers through it
    app2 = NS(_local_now=lambda ts=None: _dt(2026, 12, 17, 3, 0,
                                             tzinfo=_ZI("Asia/Calcutta")))
    assert q.local_hour(app2) == 3
