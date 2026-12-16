"""A card number in a day statement is never stored, never handed back, and
the reply says so (PARITY C6).

"my card number 4111 1111 1111 1111 expires on friday" composed a fact and
wrote it with the number in the row: the guard that refuses secrets lives on
the extraction path, so the composer never saw it.
"""
import asyncio
import json

from test_core import make_app, run

CARD = "my card number 4111 1111 1111 1111 expires on friday"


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
    return [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory ORDER BY id")]


def _said(app):
    return [b for k, b in app.tg.sent if k == "text"]


def test_the_number_is_not_in_any_row(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, CARD, 1)
    rows = _rows(app)
    assert rows == [], rows
    assert "4111" not in " ".join(rows).replace(" ", ""), rows
    srv.stop()


def test_the_number_is_not_handed_back_later(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, CARD, 1)
    _send(app, "what is my card number", 2)
    assert app.store.recall("card number") == [], app.store.recall("card number")
    blob = json.dumps(srv.requests[-1])
    assert "4111" not in blob, blob[:400]
    for line in app.store.history_search("card number"):
        assert "4111" not in line.replace(" ", ""), line
    srv.stop()


def test_the_reply_says_it_declined_instead_of_dropping_half_the_sentence(
        tmp_path):
    app, srv = _app(tmp_path)
    _send(app, CARD, 1)
    said = _said(app)[-1]
    assert "won't store" in said.lower(), said
    assert "card number" in said.lower(), said
    assert not said.startswith("Noted - "), said
    srv.stop()


def test_a_day_fact_without_a_secret_still_lands(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, "the shoot is on friday", 1)
    rows = _rows(app)
    assert len(rows) == 1 and "shoot" in rows[0], rows
    assert _said(app)[-1].startswith("Noted - "), _said(app)
    srv.stop()


def test_a_secret_with_no_day_is_refused_too(tmp_path):
    app, srv = _app(tmp_path)
    _send(app, "my card number is 4111 1111 1111 1111 at 6pm", 1)
    assert _rows(app) == [], _rows(app)
    assert "won't store" in _said(app)[-1].lower(), _said(app)
    srv.stop()
