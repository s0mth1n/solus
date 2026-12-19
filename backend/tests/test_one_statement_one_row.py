"""One statement makes one row (K3): the composed date row is the row, a
second saying of the same sentence is not another one, and a vague sentence
gets the same treatment whichever door of the memory step sees it.

THE DEFECT THIS PINS (12-19, verifier at main 7f6e6638): "my passport expires
on 4 march" left TWO live rows - the composed "my passport expires on
Thursday 4 Mar 2027", written by the day composer before the memory step, and
his raw sentence, written by the memory step's self-fallback. The fallback
fired because stored_any was false (the composer had already done the
writing) and it wrote his sentence without the already-held check that the
floor beside it applies, so one fact became two rows.

THE VAGUENESS LINE THIS ALSO PINS: a first-person sentence with nothing he
holds ("we should grab lunch sometime") is not a fact - the extractor decides
it - exactly as a hypothetical one ("i'm thinking of buying a bike") is not.
The two used to disagree because only one of them passed through the door
that applies _holds_something.
"""
import asyncio

from test_core import make_app

PASSPORT = "my passport expires on 4 march"


def _app(tmp_path, memory_answer="NOTHING"):
    # auto_memory is the product default (config.py); the fixture turns it
    # off, and the memory step is what this file is about
    app, srv = make_app(tmp_path, {
        "front": [{"content": "ok"}] * 8,
        "memory": [{"content": memory_answer}] * 8,
        "quick": [{"content": "ok"}] * 8,
    })
    app.cfg.auto_memory = True
    return app, srv


def _live(app):
    return [r["text"] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL"
        " ORDER BY id").fetchall()]


def _turn(app, text, msg_id):
    async def drive():
        await asyncio.wait_for(
            app.handle({"text": text, "message_id": msg_id}), 30)
        task = getattr(app, "_memory_task", None)
        if task is not None and not task.done():
            await asyncio.wait_for(asyncio.shield(task), 30)
    asyncio.run(drive())


def _recalled(app, query):
    got = app.store.recall(query)
    out = []
    for h in got:
        out.append(h.get("text", "") if isinstance(h, dict) else str(h))
    return out


def test_one_statement_makes_one_row_and_it_is_the_composed_one(tmp_path):
    app, srv = _app(tmp_path)
    _turn(app, PASSPORT, 7)
    rows = _live(app)
    srv.stop()
    assert len(rows) == 1, rows
    # the composed row is the one kept: the year it resolved, the weekday
    assert "2027" in rows[0] and "Mar" in rows[0], rows
    assert "Thursday" in rows[0], rows
    assert _recalled(app, "when does my passport expire"), "nothing recalled"


def test_the_same_sentence_said_again_is_still_one_row(tmp_path):
    app, srv = _app(tmp_path)
    _turn(app, PASSPORT, 7)
    _turn(app, PASSPORT, 8)
    rows = _live(app)
    srv.stop()
    assert len(rows) == 1, rows


def test_a_vague_sentence_gets_the_same_treatment_either_way(tmp_path):
    # neither carries a when, an amount, a quantity, a relationship or a
    # place, so neither is a fact about his life: the extractor's call
    for i, text in enumerate(("we should grab lunch sometime",
                              "i'm thinking of buying a bike")):
        app, srv = _app(tmp_path / f"vague{i}")
        _turn(app, text, 7)
        rows = _live(app)
        srv.stop()
        assert rows == [], (text, rows)


def test_the_line_is_not_drop_everything(tmp_path):
    # the same shape with something he holds in it is a fact, so the gate
    # above is the held-signal line rather than "first person never stores"
    app, srv = _app(tmp_path)
    _turn(app, "my sister is called Meera", 7)
    rows = _live(app)
    srv.stop()
    assert any("meera" in r.lower() for r in rows), rows
