"""The people record: a promise in passing lands against the person, the
questions answer from the record with provenance, nothing is invented, an
ambiguous name asks, a correction wins, and a worker cannot read it.
"""
import asyncio
import types

from stick import agent as ag
from stick import people, tools
from test_core import make_app


def _app(tmp_path, script=None):
    app, srv = make_app(tmp_path, script or {"front": [{"content": "Noted."}]})
    return app, srv


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=30))


def _say(app, text, mid=1):
    async def go():
        await app.handle({"text": text, "message_id": mid})
        await asyncio.sleep(0.3)
    _run(go())


def _ask(app, **args):
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.is_worker = False
    said = args.pop("_said", "")

    async def go():
        tok = ag._TURN_TEXT.set(said)
        try:
            return await tools.run_tool("person", args, ctx, app)
        finally:
            ag._TURN_TEXT.reset(tok)
    return _run(go())


def test_a_promise_in_passing_lands_against_the_person(tmp_path):
    app, srv = _app(tmp_path)
    _say(app, "I'll send Suresh the invoice tonight")
    rows = app.store.db.execute(
        "SELECT name, last_spoke FROM people").fetchall()
    assert [r["name"] for r in rows] == ["Suresh"]
    assert rows[0]["last_spoke"]                       # the clock moved
    threads = people.open_threads(app.store)
    assert threads and threads[0]["person"] == "Suresh"
    assert "invoice" in threads[0]["text"]
    srv.stop()


def test_what_do_i_owe_answers_from_the_record(tmp_path):
    app, srv = _app(tmp_path)
    _say(app, "I'll send Suresh the invoice tonight")
    got = _ask(app, op="ask", name="Suresh", want="owe")
    assert got.startswith("You owe Suresh:")
    assert "invoice" in got
    assert "(from his message)" in got            # where it came from
    srv.stop()


def test_when_did_i_last_talk_to_him(tmp_path):
    app, srv = _app(tmp_path)
    _say(app, "talked to Rahul about the flat")
    got = _ask(app, op="ask", name="Rahul", want="last")
    assert got.startswith("You last spoke about Rahul on")
    assert "on never" not in got                    # the clock actually moved
    assert people.find(app.store, "Rahul")[0][0]["last_spoke"]
    assert "from the message that mentioned them" in got
    srv.stop()


def test_a_person_he_never_mentioned_is_not_invented(tmp_path):
    app, srv = _app(tmp_path)
    got = _ask(app, op="ask", name="Vikram")
    assert "no record of anyone called Vikram" in got
    assert app.store.db.execute(
        "SELECT COUNT(*) FROM people").fetchone()[0] == 0
    # and the tool will not record someone he did not name
    got = _ask(app, op="remember", name="Vikram", text="a recruiter",
               _said="what is the weather")
    assert got.startswith("error: he did not name that person")
    srv.stop()


def test_a_name_that_matches_two_people_asks(tmp_path):
    app, srv = _app(tmp_path)
    people.ensure(app.store, "Suresh Kumar")
    people.ensure(app.store, "Suresh Patel")
    got = _ask(app, op="ask", name="Suresh")
    assert got.startswith("Which one:")
    assert "Suresh Kumar" in got and "Suresh Patel" in got
    srv.stop()


def test_a_correction_wins_over_what_was_inferred(tmp_path):
    app, srv = _app(tmp_path)
    _say(app, "Suresh is my landlord")
    got = _ask(app, op="remember", name="Suresh", kind="about",
               text="he is my landlord", _said="Suresh is my landlord")
    assert got == "Noted: Suresh - he is my landlord."
    got = _ask(app, op="correct", name="Suresh", text="he is my cousin",
               _said="actually Suresh is my cousin")
    assert got.startswith("Corrected: Suresh - he is my cousin")
    got = _ask(app, op="ask", name="Suresh")
    assert "he is my cousin" in got
    assert "landlord" not in got              # the correction wins
    srv.stop()


def test_a_background_task_cannot_read_the_record(tmp_path):
    app, srv = _app(tmp_path)
    _say(app, "I'll send Suresh the invoice")
    ctx = tools.ToolContext(app.cfg, app.store)
    ctx.is_worker = True

    async def go():
        return await tools.run_tool("person", {"op": "ask", "name": "Suresh"},
                                    ctx, app)
    assert _run(go()).startswith("refused: the people record is his alone")
    srv.stop()
