"""A negation at the end is a correction cue (gap D2).

"dinner with sam and priya is on saturday, not friday" says the same thing as
"actually, ..." at the front, and the cue list only knew about the front, so
the friday row stayed live beside the saturday one.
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


def test_a_trailing_not_replaces_the_row_it_corrects(tmp_path):
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "dinner with sam is on friday", 1)
    _send(app, "dinner with sam and priya is on saturday, not friday", 2)
    rows = _rows(app)
    assert len(rows) == 2, rows
    assert rows[0][2] == 2, rows          # the friday row retired
    live = [r[1] for r in rows if r[2] is None]
    assert len(live) == 1 and "priya" in live[0] and "Saturday" in live[0], live
    said = _said(app)[-1]
    assert "replaces" in said.lower() and "Saturday" in said, said
    srv.stop()


def test_the_same_sentence_without_the_tail_keeps_both(tmp_path):
    # the contrast: no cue, so a second guest on another day stays a second
    # dinner rather than a correction
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "dinner with sam is on friday", 1)
    _send(app, "dinner with sam and priya is on saturday", 2)
    rows = _rows(app)
    assert len(rows) == 2 and all(r[2] is None for r in rows), rows
    srv.stop()


def test_a_trailing_not_on_the_same_subject_says_what_changed(tmp_path):
    app, srv = _app(tmp_path, [{"content": "MODEL ANSWER"}] * 20)
    _send(app, "the shoot is on monday", 1)
    _send(app, "the shoot is on tuesday, not monday", 2)
    live = [r[1] for r in _rows(app) if r[2] is None]
    assert len(live) == 1 and "Tuesday" in live[0], _rows(app)
    said = _said(app)[-1]
    assert "I had Monday" in said and "now Tuesday" in said, said
    srv.stop()
