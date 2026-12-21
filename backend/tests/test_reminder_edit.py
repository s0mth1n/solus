"""Changing and cancelling a reminder he already set (main 12-17).

The reminder lane had a way to set one and a way to move one that only
understood "change it to 9pm". Driven with a model that does nothing, the
phrasings people actually use did not reach the store:

  "cancel the stretch reminder"        -> "Nothing running for that."
  "delete the stretch reminder"        -> "There was nothing in memory on
                                          that to delete."
  "move the stretch reminder to 9pm"   -> nothing moved
  "make that 9pm instead"              -> nothing moved

while "change it to 9pm" worked. A reminder he cannot stop is the same
shape as a watch he cannot stop, and a reminder he cannot move without
cancelling it is the one main named next.
"""
import asyncio
import time

from test_core import make_app, run


def _app(tmp_path):
    # a model that does nothing: what is pinned here is the code path, not
    # whether a model chose to call a tool
    return make_app(tmp_path, {"front": [{"content": "ok"} for _ in range(6)]})


def _say(app, text, mid=2):
    async def go():
        # A CANCEL IS SHOWN BEFORE IT HAPPENS (no-commands, part C), so the
        # turn may park on a card; answer it the way he would and finish.
        task = asyncio.create_task(app.handle({"text": text,
                                               "message_id": mid}))
        for _ in range(100):
            await asyncio.sleep(0.02)
            live = [k for k, p in app.pending_approvals.items()
                    if not p.get("answered")]
            if live:
                tid = max(live)
                await app._callback({"data": f"ap:{tid}",
                                     "callback_id": "cb",
                                     "message_id": 91})
                break
        await asyncio.wait_for(task, 60)
        await asyncio.sleep(1.0)
    run(go())
    return [t for k, t in app.tg.sent if k == "text"]


def _hour(app, ts):
    """The hour a due epoch lands on, read in HIS zone."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.fromtimestamp(ts, ZoneInfo(app.cfg.timezone)).hour


def _reminders(app):
    return [dict(r) for r in app.store.db.execute(
        "SELECT id, text, due FROM reminders WHERE fired=0").fetchall()]


def test_cancel_a_reminder_by_the_words_he_set_it_with(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.store.reminder_add(time.time() + 3 * 3600, "stretch", msg_id=1)
        said = _say(app, "cancel the stretch reminder")
        assert _reminders(app) == [], said
        assert any("stretch" in t for t in said), said
        assert not any("Nothing running" in t for t in said), said
    finally:
        srv.stop()


def test_delete_is_the_same_request_as_cancel(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.store.reminder_add(time.time() + 3 * 3600, "stretch", msg_id=1)
        said = _say(app, "delete the stretch reminder")
        assert _reminders(app) == [], said
        # and it is not answered as a memory deletion
        assert not any("memory" in t.lower() for t in said), said
    finally:
        srv.stop()


def test_cancelling_one_of_two_asks_which_rather_than_guessing(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.store.reminder_add(time.time() + 3600, "call the bank", msg_id=1)
        app.store.reminder_add(time.time() + 7200, "stretch", msg_id=1)
        said = _say(app, "cancel the reminder")
        assert len(_reminders(app)) == 2, said
        assert any("which" in t.lower() for t in said), said
    finally:
        srv.stop()


def test_move_a_reminder_named_the_way_he_names_it(tmp_path):
    app, srv = _app(tmp_path)
    try:
        rid = app.store.reminder_add(time.time() + 3 * 3600, "stretch",
                                     msg_id=1)
        said = _say(app, "move the stretch reminder to 9pm")
        due = app.store.db.execute(
            "SELECT due FROM reminders WHERE id=?", (rid,)).fetchone()["due"]
        assert _hour(app, due) == 21, (due, said)
        assert any("stretch" in t for t in said), said
    finally:
        srv.stop()


def test_make_that_nine_is_a_move_not_a_new_task(tmp_path):
    app, srv = _app(tmp_path)
    try:
        rid = app.store.reminder_add(time.time() + 3 * 3600, "stretch",
                                     msg_id=1)
        said = _say(app, "make that 9pm instead")
        due = app.store.db.execute(
            "SELECT due FROM reminders WHERE id=?", (rid,)).fetchone()["due"]
        assert _hour(app, due) == 21, (due, said)
    finally:
        srv.stop()
