"""Every user-facing send leaves a row.

On his box a 110-character line went to Telegram at 11:43:46 and no table
held it afterwards: the newest stored message was two hours older, and
outbound, held_messages, audit and history_archive were all empty. A send
that cannot be accounted for is a defect whether or not it arrived,
because nothing can then answer what he was told (main 12-16).

The invariant these pin: no send exists without a row. Each case drives a
real proactive path through the real code and then looks in the store.
"""

import asyncio
import time

from test_core import make_app, run


def _rows(app, since):
    return [(r[0], str(r[1])) for r in app.store.db.execute(
        "SELECT role, content FROM messages WHERE ts >= ? ORDER BY id",
        (since,)).fetchall()]


def _drive(tmp_path, fn):
    app, srv = make_app(tmp_path, {"front": [{"content": "?"}]})
    since = time.time() - 1

    async def go():
        await fn(app)
        await asyncio.sleep(0.15)

    try:
        run(go())
        said = [b for k, b in app.tg.sent if k == "text"]
        rows = _rows(app, since)
    finally:
        srv.stop()
    return said, rows


def test_a_boot_backup_line_leaves_a_row(tmp_path):
    async def go(app):
        app._boot_backup_line = ("backup: none has been taken yet - the "
                                 "weekly job makes the first one")
        await app._say_boot_backup()
    said, rows = _drive(tmp_path, go)
    assert said, "the line never went out"
    assert rows == [("assistant", said[-1])], rows


def test_a_boot_disk_line_leaves_a_row(tmp_path):
    async def go(app):
        app._boot_disk_line = "disk: 91% full, so I will stop taking big jobs"
        await app._say_boot_disk()
    said, rows = _drive(tmp_path, go)
    assert said, "the line never went out"
    assert rows == [("assistant", said[-1])], rows


def test_the_heartbeat_check_in_leaves_a_row(tmp_path):
    async def go(app):
        await app.heartbeat.send("Morning check-in: nothing needs you today.")
    said, rows = _drive(tmp_path, go)
    assert said, "the check-in never went out"
    assert rows == [("assistant", said[-1])], rows


def test_a_line_that_already_recorded_itself_is_not_written_twice(tmp_path):
    # _poll_say says the line AND records it; the funnel records it too now,
    # so without the dedupe every poller notice would appear twice
    async def go(app):
        await app._poll_say("Telegram polling is back.")
    said, rows = _drive(tmp_path, go)
    assert len(rows) == 1, rows
    assert rows[0][1] == "Telegram polling is back."


def test_two_different_lines_are_two_rows(tmp_path):
    async def go(app):
        await app._say("first line")
        await app._say("second line")
    _said, rows = _drive(tmp_path, go)
    assert [r[1] for r in rows] == ["first line", "second line"], rows
