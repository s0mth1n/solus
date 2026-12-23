"""The same person in two places: what he told it, and what a group said.

The two stay apart, the answers say which is which, and a person only ever
seen in a group has no record from him.
"""
import asyncio
import time

from stick import groups, people, tools
from test_core import make_app

OWNER, RAHUL = 42, 77
CHAT = -1001234
TITLE = "Badminton"


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok."}]})
    app.tg.owner_id = OWNER
    return app, srv


def _tool(app, **args):
    ctx = tools.ToolContext(app.cfg, app.store)

    async def go():
        tok = None
        return await tools.run_tool("person", args, ctx, app)
    return _run(go())


def _told(app, name, text, kind="about"):
    """What he says in his own chat about someone."""
    pid = people.ensure(app.store, name)
    people.add_fact(app.store, pid, kind, text, source="his message")


def _said_in_group(app, name, who="Rahul", text=None):
    """What was said about someone in a group."""
    groups.enable(app.store, CHAT, title=TITLE, triggers=[RAHUL])
    app.store.group_log_add(CHAT, 1, RAHUL, who,
                            text or f"{name} is bringing the net", ts=time.time())
    app.store.group_owner_here(CHAT)


def test_what_he_told_it_and_what_a_group_said_are_two_answers(tmp_path):
    app, srv = _app(tmp_path)
    _told(app, "Suresh", "Suresh is my landlord")
    _said_in_group(app, "Suresh")
    mine = _tool(app, **{"op": "ask", "name": "Suresh", "from": "you"})
    assert "Suresh is my landlord" in mine
    assert "bringing the net" not in mine
    theirs = _tool(app, **{"op": "ask", "name": "Suresh", "from": "group",
                           "group": TITLE})
    assert "bringing the net" in theirs
    assert "landlord" not in theirs
    assert theirs.startswith("What was said about Suresh in Badminton:")
    srv.stop()


def test_the_default_answer_carries_what_he_told_it(tmp_path):
    app, srv = _app(tmp_path)
    _told(app, "Suresh", "Suresh is my landlord")
    _said_in_group(app, "Suresh")
    got = _tool(app, op="ask", name="Suresh")
    assert "landlord" in got
    assert "(from his message" in got          # where it came from
    assert "bringing the net" not in got       # group material stays out
    srv.stop()


def test_a_person_only_seen_in_a_group_has_no_record_from_him(tmp_path):
    app, srv = _app(tmp_path)
    _said_in_group(app, "Vikram", text="Vikram has the keys")
    got = _tool(app, op="ask", name="Vikram")
    assert "no record of anyone called Vikram from you" in got
    assert f"the group {TITLE}" in got          # where the little came from
    assert "has the keys" not in got            # and it is not quoted here
    # asking about that group gives the line, with who said it
    got = _tool(app, **{"op": "ask", "name": "Vikram", "from": "group",
                        "group": TITLE})
    assert "Vikram has the keys" in got
    assert "- Rahul, " in got
    srv.stop()


def test_what_a_person_says_in_a_group_never_becomes_his_record(tmp_path):
    app, srv = _app(tmp_path)

    async def go():
        await app.handle({"text": "I'm Vikram, I'll bring the net",
                          "message_id": 1, "chat_id": CHAT,
                          "chat_title": TITLE, "chat_type": "supergroup",
                          "from_id": RAHUL, "from_name": "Vikram",
                          "mentioned": True})
        await asyncio.sleep(0.3)
    groups.enable(app.store, CHAT, title=TITLE, triggers=[RAHUL])
    _run(go())
    assert app.store.db.execute(
        "SELECT COUNT(*) FROM people").fetchone()[0] == 0
    assert app.store.db.execute(
        "SELECT COUNT(*) FROM person_facts").fetchone()[0] == 0
    srv.stop()


def test_nothing_crosses_that_he_did_not_say(tmp_path):
    app, srv = _app(tmp_path)
    _told(app, "Suresh", "Suresh is my landlord")
    # an inferred fact, not his words: it must not answer the "from you" ask
    pid = people.ensure(app.store, "Suresh")
    people.add_fact(app.store, pid, "about", "Suresh likes cricket",
                    source="inferred")
    got = _tool(app, **{"op": "ask", "name": "Suresh", "from": "you"})
    assert "landlord" in got
    assert "cricket" not in got
    srv.stop()


def test_the_person_tool_is_still_refused_inside_a_group(tmp_path):
    app, srv = _app(tmp_path)
    _told(app, "Suresh", "Suresh is my landlord")
    groups.enable(app.store, CHAT, title=TITLE, triggers=[RAHUL])
    ctx = tools.ToolContext(app.cfg, app.store)
    tok = groups.set_current(CHAT, owner=True, from_id=OWNER, from_name="C")
    try:
        async def go():
            return await tools.run_tool("person",
                                        {"op": "ask", "name": "Suresh"},
                                        ctx, app)
        got = _run(go())
    finally:
        groups.reset(tok)
    assert got.startswith("refused:")
    assert "this is a group" in got
    assert "landlord" not in got
    srv.stop()


def test_a_group_he_is_not_in_is_not_quoted(tmp_path):
    app, srv = _app(tmp_path)
    other = -1007777
    app.store.group_upsert(other, title="Random group", enabled=False)
    app.store.group_log_add(other, 1, RAHUL, "Ann", "Suresh owes me money")
    got = _tool(app, op="ask", name="Suresh")
    assert "owes me money" not in got
    got = _tool(app, **{"op": "ask", "name": "Suresh", "from": "group",
                        "group": "Random group"})
    assert got.startswith("error: I am not in a group called Random group")
    srv.stop()
