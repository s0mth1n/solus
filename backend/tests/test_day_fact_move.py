""""Move it to monday": the pronoun is the thing he said a turn ago (12-19).

Two defects in one sentence. The subject group in the move reader was three
characters long, so "it" never matched and the sentence never reached the
composer at all; and when it did, the pronoun was refused outright, so the
change vanished. He says a thing once and then changes it - that is the shape
he uses most.

The binding rule: bind to the newest live row the composer itself wrote, in
its own shape ("<subject> is on <Day> <d MMM YYYY>"), so a verbatim fact or a
time-only row cannot be mistaken for the thing he wants moved. When there is
nothing to bind to, ASK - never vanish.
"""
import asyncio

from evals.behaviour import Door


def _live(d):
    return [r["text"] for r in d.rows(
        "SELECT text FROM memory WHERE superseded_by IS NULL")]


def test_a_move_with_a_pronoun_changes_the_thing_he_said():
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("the shoot is on friday")
            await d.say("move it to monday")
            rows = _live(d)
            assert len(rows) == 1, rows
            assert "Monday" in rows[0], rows
            assert "shoot" in rows[0].lower(), rows

    asyncio.run(go())


def test_the_binding_skips_a_row_the_composer_did_not_write():
    """A fact between the two turns is not the thing he wants moved, and the
    correction must still land - this is the case that raised UnboundLocalError
    in the supersede loop and left both rows live.

    Auto-memory is on here so the debt row is actually stored between them:
    the door alone would not write it, and the test would pass without ever
    exercising the skip it is named for."""
    import tempfile
    from test_core import make_app, run
    td = tempfile.mkdtemp()
    app, srv = make_app(td, {"front": [{"content": "Got it."}]})
    app.cfg.auto_memory = True

    async def extract(text, one_thought=False):
        return {"content": "NOTHING"}

    app._auto_remember_call = extract

    async def go():
        for i, s in enumerate(["the shoot is on friday",
                               "I owe sam 500 rupees",
                               "move it to monday"], 1):
            await app.handle({"text": s, "message_id": i})

    run(go())
    rows = [r[0] for r in app.store.db.execute(
        "SELECT text FROM memory WHERE superseded_by IS NULL").fetchall()]
    srv.stop()
    shoots = [r for r in rows if "shoot" in r.lower()]
    assert len(shoots) == 1, rows
    assert "Monday" in shoots[0], rows
    assert any("500" in r for r in rows), rows


def test_a_move_with_nothing_to_bind_to_asks_instead_of_vanishing():
    async def go():
        async with Door({"front": [{"content": "Got it."}],
                         "worker": []}) as d:
            await d.say("move it to monday")
            assert _live(d) == [], _live(d)
            said = d.last()
            assert "moved" in said.lower(), said

    asyncio.run(go())
