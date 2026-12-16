"""A time with no weekday is still a fact he stated (gap D1).

"the flight from pune is at 6pm" reached the model and stored nothing, so the
row he trusts never carried the time. The composer now writes it, with the
same guard the day composer uses: an ask or an instruction that names a time
is not a fact.
"""
import asyncio

from test_core import make_app, run


def _app(tmp_path, front):
    return make_app(tmp_path, {"front": front,
                               "memory": [{"content": "NOTHING"}] * 8,
                               "quick": [{"content": "ok"}] * 6})


def _send(app, text, mid):
    async def go():
        await app.handle({"text": text, "message_id": mid, "chat_id": 555})
        await asyncio.sleep(0.2)

    run(go())


def _rows(app):
    return [(r["id"], r["text"], r["superseded_by"]) for r in app.store.db.execute(
        "SELECT id, text, superseded_by FROM memory ORDER BY id")]


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_a_time_with_no_weekday_is_stored(tmp_path):
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "the flight from pune is at 6pm", 1)
    rows = _rows(app)
    assert len(rows) == 1, rows
    assert rows[0][1] == "the flight from pune is at 6pm", rows
    assert _said(app)[-1] == "Noted - the flight from pune is at 6pm.", _said(app)
    srv.stop()


def test_the_time_is_kept_as_he_said_it(tmp_path):
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "the meeting is at 4:30 pm", 1)
    _send(app, "my flight from pune is at 6 p.m.", 2)
    rows = [r[1] for r in _rows(app)]
    assert "the meeting is at 4:30pm" in rows, rows
    assert "my flight from pune is at 6pm" in rows, rows
    srv.stop()


def test_an_ask_or_an_instruction_naming_a_time_stores_nothing(tmp_path):
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "can you book the cab at 6pm", 1)
    _send(app, "email him at 6pm about the rent", 2)
    _send(app, "remind me at 6pm", 3)
    assert _rows(app) == [], _rows(app)
    assert all(t == "MODEL ANSWER" for t in _said(app)), _said(app)
    srv.stop()


def test_a_restated_time_is_a_correction(tmp_path):
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "the meeting is at 4pm", 1)
    _send(app, "the meeting is at 5pm", 2)
    live = [r[1] for r in _rows(app) if r[2] is None]
    assert live == ["the meeting is at 5pm"], _rows(app)
    srv.stop()


def test_a_weekday_statement_still_takes_the_day_composer(tmp_path):
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "the shoot is on friday", 1)
    rows = [r[1] for r in _rows(app)]
    assert len(rows) == 1 and "Friday" in rows[0], rows
    srv.stop()
