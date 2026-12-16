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
        await app.handle({"text": text, "message_id": mid})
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
        said = _say(app, "what's on for tomorrow")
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
