"""One question, two tables (main 12-17).

A one-shot reminder lives in `reminders`; a scheduled job lives in
`schedules`. Every question he asks about what he has set is one question,
and it has to read both - the split is what let the cancel lane miss
reminders, and it is what makes "what have I got set" answerable or not.

Driven with a model that does nothing, on main every one of these got "ok":
nothing reads the two tables together, and there is no tool that lists
reminders at all.
"""
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from test_core import make_app, run


def _app(tmp_path, hour=6):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}
                                             for _ in range(4)]})
    app._local_now = lambda *a, **k: datetime(
        2026, 12, 17, hour, 0, tzinfo=ZoneInfo(app.cfg.timezone))
    return app, srv


def _due(app, hour):
    return datetime(2026, 12, 17, hour, 0,
                    tzinfo=ZoneInfo(app.cfg.timezone)).timestamp()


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


def _both(app):
    """One reminder and one job, in the two different tables."""
    app.store.reminder_add(_due(app, 9), "call the bank", msg_id=1)
    app.store.schedule_add(None, _due(app, 17), "daily standup",
                           creator="owner")


def test_what_have_i_got_set_names_both_tables(tmp_path):
    app, srv = _app(tmp_path)
    try:
        _both(app)
        said = _say(app, "what have I got set")
        line = " ".join(said)
        assert "call the bank" in line, said
        assert "daily standup" in line, said
        assert "ok" not in [t.strip() for t in said], said
    finally:
        srv.stop()


def test_whats_on_for_tomorrow_reads_both_tables(tmp_path):
    app, srv = _app(tmp_path)
    try:
        app.store.reminder_add(_due(app, 9) + 86400, "call the bank", msg_id=1)
        app.store.schedule_add(None, _due(app, 17) + 86400, "daily standup",
                               creator="owner")
        # "what's on for tomorrow" is a question about his whole day, and
        # since #369 it goes to the front turn's day_view, which reads both of
        # these tables and his calendar and commitments as well
        # (tests/test_the_owner_of_the_fact_answers.py). The lane keeps the
        # words that name what Stick set, and still reads both tables.
        said = _say(app, "what have I got set for tomorrow")
        line = " ".join(said)
        assert "call the bank" in line, said
        assert "daily standup" in line, said
    finally:
        srv.stop()


def test_nothing_set_says_so_rather_than_ok(tmp_path):
    app, srv = _app(tmp_path)
    try:
        said = _say(app, "what have I got set")
        assert any("Nothing" in t for t in said), said
    finally:
        srv.stop()


def test_cancel_the_morning_one_across_both_tables(tmp_path):
    """The bucket form: "the morning one" is a time, not a name, and the
    move lane has read buckets for months while the cancel lane has not."""
    app, srv = _app(tmp_path)
    try:
        _both(app)
        said = _say(app, "cancel the morning one")
        rem = app.store.db.execute(
            "SELECT text FROM reminders WHERE fired=0").fetchall()
        sch = app.store.db.execute(
            "SELECT text FROM schedules WHERE active=1").fetchall()
        assert [r["text"] for r in rem] == [], said
        assert [r["text"] for r in sch] == ["daily standup"], said
        assert any("bank" in t for t in said), said
        assert not any("Nothing running" in t for t in said), said
    finally:
        srv.stop()


def test_list_my_reminders_and_what_am_i_tracking_read_both(tmp_path):
    """"what have I got set" was the only phrasing held; the other two he
    would say got "ok" on main (gate 12-17)."""
    for phrase in ("list my reminders", "what am I tracking"):
        # its own data dir: two apps on one tmp_path share a store and a
        # mock server port
        app, srv = _app(tmp_path / phrase.replace(" ", "_"))
        try:
            _both(app)
            line = " ".join(_say(app, phrase))
            assert "call the bank" in line, (phrase, line)
            assert "daily standup" in line, (phrase, line)
        finally:
            srv.stop()


def test_a_paused_job_is_still_something_he_set(tmp_path):
    """"what have I got set" was silent about a job he had paused while the
    list tool showed it (gate 12-17)."""
    app, srv = _app(tmp_path)
    try:
        sid = app.store.schedule_add(None, _due(app, 17), "daily standup",
                                     creator="owner")
        app.store.schedule_set_active(sid, False, tz=app.cfg.timezone)
        line = " ".join(_say(app, "what have I got set"))
        assert "daily standup" in line, line
        assert "paused" in line, line
    finally:
        srv.stop()


def test_two_in_the_same_bucket_ask_rather_than_pick_one(tmp_path):
    """The more-than-one guard, pinned: with two morning items it must ask
    and cancel neither (gate 12-17: elif False left the suite green)."""
    app, srv = _app(tmp_path)
    try:
        app.store.reminder_add(_due(app, 9), "call the bank", msg_id=1)
        app.store.reminder_add(_due(app, 10), "take the pills", msg_id=1)
        said = _say(app, "cancel the morning one")
        left = [r["text"] for r in app.store.db.execute(
            "SELECT text FROM reminders WHERE fired=0").fetchall()]
        assert sorted(left) == ["call the bank", "take the pills"], said
        assert any("Which one" in t for t in said), said
    finally:
        srv.stop()
