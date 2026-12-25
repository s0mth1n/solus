"""What one group taught it must not follow him into another, or into his own
chat: two groups and a private store, counted before and after.
"""
import asyncio
import re
import time

from stick import groups, tools
from test_core import make_app

OWNER, RAHUL = 42, 77
A, B = -1001111, -1002222


def _body(text):
    """What the block says, without the envelope: group chatter is handed to
    the model wrapped as untrusted data (row 132, 12-17), and these tests are
    about the words in it."""
    m = re.search(r'<untrusted\b[^>]*>\n(.*)\n</untrusted>\s*$', str(text),
                  re.S)
    return m.group(1) if m else str(text)



def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def _app(tmp_path, script=None):
    app, srv = make_app(tmp_path, {"front": script or [{"content": "ok."}]})
    app.tg.owner_id = OWNER
    groups.enable(app.store, A, title="Badminton", triggers=[RAHUL])
    groups.enable(app.store, B, title="Chess club", triggers=[RAHUL])
    return app, srv


def _turn(app, text, chat, mid=1, who=RAHUL, name="Rahul"):
    async def go():
        await app.handle({"text": text, "message_id": mid, "chat_id": chat,
                          "chat_title": "Badminton", "chat_type": "supergroup",
                          "from_id": who, "from_name": name,
                          "mentioned": True})
        await asyncio.sleep(0.3)
    _run(go())


def _note(app, chat, text, mid=1):
    tok = groups.set_current(chat, owner=False, from_id=RAHUL,
                             from_name="Rahul")
    ctx = tools.ToolContext(app.cfg, app.store)

    async def go():
        return await tools.run_tool("remember", {"kind": "fact",
                                                 "text": text}, ctx, app)
    try:
        return _run(go())
    finally:
        groups.reset(tok)


def _tool(app, chat, name, args):
    ctx = tools.ToolContext(app.cfg, app.store)
    tok = groups.set_current(chat, owner=False, from_id=RAHUL,
                             from_name="Rahul") if chat else None

    async def go():
        return await tools.run_tool(name, args, ctx, app)
    try:
        return _run(go())
    finally:
        if tok is not None:
            groups.reset(tok)


def _counts(app):
    q = app.store.db.execute
    return {
        "notes_a": len(app.store.group_memory_all(A)),
        "notes_b": len(app.store.group_memory_all(B)),
        "log_a": len(app.store.group_log_since(A, 0)),
        "log_b": len(app.store.group_log_since(B, 0)),
        "memory": q("SELECT COUNT(*) FROM memory").fetchone()[0],
        "people": q("SELECT COUNT(*) FROM people").fetchone()[0],
        "facts": q("SELECT COUNT(*) FROM person_facts").fetchone()[0],
    }


def test_a_fact_from_one_group_is_not_available_in_another(tmp_path):
    app, srv = _app(tmp_path)
    _note(app, A, "court 3 is booked under my name")
    # asking in the second group surfaces nothing from the first
    got = _tool(app, B, "recall", {"query": "court 3"})
    assert "court 3" not in got
    assert "Nothing in this group's notes matches" in got
    got = _body(_tool(app, B, "group_memory",
                      {"op": "list", "name": "Chess club"}))
    assert got == "Nothing is kept from Chess club."
    # and the first group's own answer still works
    got = _tool(app, A, "recall", {"query": "court 3"})
    assert "court 3 is booked under my name" in got
    srv.stop()


def test_a_group_fact_is_not_used_to_answer_a_private_question(tmp_path):
    app, srv = _app(tmp_path)
    _note(app, A, "court 3 is booked under my name")
    ctx = tools.ToolContext(app.cfg, app.store)

    async def go():
        return await tools.run_tool("recall", {"query": "court 3"}, ctx, app)
    got = _run(go())                      # his own chat: no group set
    assert "court 3" not in got
    # the answer is the miss line, not the group's fact. The pin moved with
    # the wording (recall: nothing remembered says so, 9dd3e2ad): a blank
    # memory block let the answer fill the gap with general knowledge that
    # then looked like something he had told me, so the miss is now one
    # plain line saying so. "no memory found" was the bare tool phrase it
    # replaced, and this test was the last place still asking for it.
    assert got.startswith("- nothing remembered about that"), got
    assert "I have nothing of yours on it" in got, got
    srv.stop()


def test_a_members_remark_does_not_become_a_profile(tmp_path):
    app, srv = _app(tmp_path)
    before = _counts(app)
    # a member says it in the group: nothing about them is recorded for him
    _turn(app, "I'll send Suresh the invoice tonight, and Rahul is my "
               "landlord", A)
    after = _counts(app)
    assert after["people"] == before["people"] == 0
    assert after["facts"] == before["facts"] == 0
    assert app.store.db.execute(
        "SELECT COUNT(*) FROM people").fetchone()[0] == 0
    srv.stop()


def test_the_private_record_is_not_readable_inside_a_group(tmp_path):
    app, srv = _app(tmp_path)
    ctx = tools.ToolContext(app.cfg, app.store)

    async def keep():
        return await tools.run_tool("remember", {"kind": "fact",
                                                 "text": "my locker code is "
                                                         "4417"}, ctx, app)
    _run(keep())
    for name, args in (("person", {"op": "ask", "name": "Suresh"}),
                       ("history_search", {"query": "locker"}),
                       ("self_report", {}),
                       ("commitment", {"text": "send the invoice"})):
        got = _tool(app, A, name, args)
        assert got.startswith("refused:"), (name, got)
        assert "this is a group" in got
    # the private fact itself never comes out in the group
    got = _tool(app, A, "recall", {"query": "locker code"})
    assert "4417" not in got
    srv.stop()


def test_another_groups_memory_is_refused_from_inside_a_group(tmp_path):
    app, srv = _app(tmp_path)
    _note(app, A, "court 3 is booked under my name")
    got = _tool(app, B, "group_memory", {"op": "list", "name": "Badminton"})
    assert got.startswith("refused:")
    assert "only the group it is in" in got
    got = _tool(app, B, "group_digest", {"name": "Badminton"})
    assert got.startswith("refused:")
    # the same question from his own chat is fine
    got = _tool(app, None, "group_memory", {"op": "list", "name": "Badminton"})
    assert "court 3 is booked under my name" in got
    srv.stop()


def test_nothing_crosses_two_groups_and_the_private_store(tmp_path):
    app, srv = _app(tmp_path)
    _note(app, A, "court 3 is booked under my name")
    _turn(app, "bring the net on saturday", A, mid=2)
    before = _counts(app)
    # a whole turn in the second group, and one in his own chat
    _turn(app, "chess club is cancelled", B, mid=3)
    _turn(app, "stick what is the net for", B, mid=4)
    ctx = tools.ToolContext(app.cfg, app.store)

    async def private():
        return await tools.run_tool("recall", {"query": "court 3"}, ctx, app)
    got = _run(private())
    after = _counts(app)
    assert "court 3" not in got
    assert after["notes_a"] == before["notes_a"]
    assert after["notes_b"] == before["notes_b"] == 0
    assert after["memory"] == before["memory"]      # no private fact either
    assert after["people"] == before["people"] == 0
    # and what the second group said never shows up in the first
    got = _tool(app, A, "recall", {"query": "chess club"})
    assert "chess club" not in got
    srv.stop()
