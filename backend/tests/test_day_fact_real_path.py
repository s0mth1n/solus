"""The acceptance pass's own three sentences, on the real turn path.

Main's pass (43b6eac) found the guard passing its own tests and the turn
still storing asks as facts: the guard was not on the path a real message
takes. These three are the pass's sentences, sent through app.handle, so
the composer cannot be fixed in one place and bypassed in another.
"""
import asyncio

from test_core import make_app, run
from stick.agent import _next_weekday_on
import datetime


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
    return [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory ORDER BY id")]


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_an_instruction_to_email_is_not_stored_as_a_fact(tmp_path):
    # "email my landlord that I'll pay the rent on friday" was stored as
    # "the email my landlord that I'll pay the rent is on Friday 18 Dec 2026"
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "email my landlord that I'll pay the rent on friday", 1)
    assert _rows(app) == [], _rows(app)
    assert _said(app)[-1] == "MODEL ANSWER", _said(app)
    srv.stop()


def test_an_ask_to_email_is_not_stored_as_a_fact(tmp_path):
    # "can you email the landlord on friday" was stored as
    # "the can you email the landlord is on Friday 18 Dec 2026"
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "can you email the landlord on friday", 1)
    assert _rows(app) == [], _rows(app)
    assert _said(app)[-1] == "MODEL ANSWER", _said(app)
    srv.stop()


def test_a_place_in_the_subject_keeps_his_my_and_one_is(tmp_path):
    # "no, my flight is to Delhi on friday" was stored as
    # "the flight is to Delhi is on Friday 18 Dec 2026": the determiner he
    # used was dropped and the sentence carried two verbs
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "no, my flight is to Delhi on friday", 1)
    rows = _rows(app)
    assert len(rows) == 1, rows
    want = ("my flight to Delhi is on Friday "
            + _next_weekday_on("friday", datetime.date.today()))
    assert rows[0] == want, rows
    assert "is to" not in rows[0] and rows[0].count(" is ") == 1, rows
    srv.stop()


def test_a_plain_statement_still_lands(tmp_path):
    # the guard must not take the facts with it
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "the shoot is on monday", 1)
    rows = _rows(app)
    assert len(rows) == 1 and "shoot" in rows[0], rows
    assert _said(app)[-1].startswith("Noted - "), _said(app)
    srv.stop()
