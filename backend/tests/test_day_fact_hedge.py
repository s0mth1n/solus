"""A hedge makes the day fact tentative, and the hedge is not part of the
subject (PARITY C5).

"maybe the dinner is on friday" was stored as a confirmed fact, and the row
read "the maybe the dinner is on Friday 18 Dec 2026": his uncertainty was
dropped and the cue word was kept as if it were a noun.
"""
import asyncio

from test_core import make_app, run


def _app(tmp_path):
    return make_app(tmp_path, {"front": [{"content": "MODEL ANSWER"}] * 20,
                               "memory": [{"content": "NOTHING"}] * 8,
                               "quick": [{"content": "ok"}] * 6})


def _send(app, text, mid):
    async def go():
        await app.handle({"text": text, "message_id": mid, "chat_id": 555})
        await asyncio.sleep(0.2)

    run(go())


def _rows(app):
    return [(r["text"], r["status"]) for r in app.store.db.execute(
        "SELECT text, status FROM memory ORDER BY id")]


def test_a_hedged_day_fact_is_tentative(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, "maybe the dinner is on friday", 1)
    rows = _rows(app)
    assert len(rows) == 1, rows
    text, status = rows[0]
    assert status == "tentative", rows
    assert text == "the dinner is on Friday " + text.split(" on Friday ")[1], text
    assert "maybe" not in text.lower(), text
    srv.stop()


def test_other_hedges_read_the_same_way(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, "perhaps the shoot is on monday", 1)
    _send(app, "i think the dentist appointment is on tuesday", 2)
    rows = _rows(app)
    assert len(rows) == 2, rows
    assert all(status == "tentative" for _, status in rows), rows
    assert all("perhaps" not in t.lower() and "think" not in t.lower()
               for t, _ in rows), rows
    srv.stop()


def test_a_plain_statement_is_still_confirmed(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, "the shoot is on friday", 1)
    rows = _rows(app)
    assert len(rows) == 1 and rows[0][1] == "confirmed", rows
    srv.stop()


def test_saying_it_again_without_the_hedge_confirms_it(tmp_path):
    # he came back sure: one live row, and it is confirmed
    app, srv = _app(tmp_path)
    _send(app, "maybe the dinner is on friday", 1)
    _send(app, "the dinner is on friday", 2)
    live = [r for r in app.store.db.execute(
        "SELECT text, status, superseded_by FROM memory WHERE superseded_by IS NULL")]
    assert len(live) == 1, [dict(r) for r in live]
    assert live[0]["status"] == "confirmed", dict(live[0])
    srv.stop()
