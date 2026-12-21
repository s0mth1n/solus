"""The acknowledgement says which schedule was actually set (#287).

A repeating job was acknowledged with the one-shot sentence: "Reminder set
for Wed 17 Dec, 12:30 AM: check the box". It does not repeat, it is not a
reminder, and the one word that would have told him the difference - every
day - was in the row the acknowledgement had just written and never read.

The ack is composed from the committed row: a repeat says it repeats, the
cadence where it can be rendered faithfully (an arbitrary cron expression is
shown, not interpreted), the next time in his zone, and the schedule id. A
one-shot acknowledgement keeps its sentence word for word.
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import make_app  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 17, 9, 5, tzinfo=IST)


def _turn(tmp_path, text):
    """One real turn, answered in code, with every send captured."""
    app, srv = make_app(tmp_path, {"front": [{"content": "ok"}], "worker": []})
    app.cfg.timezone = "Asia/Calcutta"
    app._local_now = lambda ts=None: NOW
    try:
        asyncio.run(asyncio.wait_for(app.handle(
            {"text": text, "message_id": 1}), 30))
    finally:
        srv.stop()
    said = [b for k, b in app.tg.sent if k == "text"]
    return app, said


def _rows(app):
    return [dict(r) for r in app.store.db.execute(
        "SELECT id, cron, every_seconds, next_due, text FROM schedules"
    ).fetchall()]


def test_a_daily_job_is_acknowledged_as_a_repeat(tmp_path):
    app, said = _turn(tmp_path, "set a daily reminder at 12:30 am to check "
                                "the box")
    rows = _rows(app)
    assert len(rows) == 1, rows
    row = rows[0]
    # the cadence is the row's, cross-checked against the stored cron
    assert row["cron"] == "30 0 * * *", row
    acks = [s for s in said if "check the box" in s]
    assert len(acks) == 1, said
    ack = acks[0]
    assert "every day" in ack.lower(), ack
    expected_local_next = datetime.fromtimestamp(
        row["next_due"], IST).strftime("%-I:%M %p")
    assert expected_local_next in ack, (expected_local_next, ack)
    assert not ack.startswith("Reminder set for "), ack
    # it names the row it is about
    assert f"#{row['id']}" in ack, ack


def test_a_one_shot_acknowledgement_is_unchanged(tmp_path):
    """The control: a one-shot keeps the sentence it has always had, word for
    word - this change must not rewrite the reminder line."""
    app, said = _turn(tmp_path, "remind me at 6pm to call the bank")
    rows = [dict(r) for r in app.store.db.execute(
        "SELECT due, text FROM reminders").fetchall()]
    assert len(rows) == 1, rows
    due = datetime.fromtimestamp(rows[0]["due"], IST)
    expected = ("Reminder set for " + due.strftime("%a %d %b") + ", "
                + due.strftime("%-I:%M %p") + ": " + rows[0]["text"])
    acks = [s for s in said if "Reminder set for" in s]
    assert len(acks) == 1, said
    # the whole sentence, not a prefix: a prefix assertion on a line we
    # promised word for word passes while the sentence drifts (review, #287)
    assert acks[0].splitlines()[0] == expected, (expected, acks[0])
    assert "every day" not in acks[0].lower(), acks[0]
