"""What a group's memory holds, and forgetting it: the list with who and
when, one entry or the lot, no derived copy left behind, and a stranger
still creating nothing.
"""
import asyncio
import re
import time

from stick import groups, tools
from stick.store import Store
from test_core import make_app

OWNER, RAHUL, STRANGER = 42, 77, 99
CHAT = -1001234
TITLE = "Badminton"


def _body(text):
    """What the block says, without the envelope: group chatter is handed to
    the model wrapped as untrusted data (row 132, 12-17), and these tests are
    about the words in it."""
    m = re.search(r'<untrusted\b[^>]*>\n(.*)\n</untrusted>\s*$', str(text),
                  re.S)
    return m.group(1) if m else str(text)



def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def _app(tmp_path):
    app, srv = make_app(tmp_path, {"front": [{"content": "ok."}]})
    app.tg.owner_id = OWNER
    groups.enable(app.store, CHAT, title=TITLE, triggers=[RAHUL])
    return app, srv


def _note(app, text, who=RAHUL, name="Rahul", mid=1, ago=60):
    """A note taken in the group, the way a group turn takes one."""
    tok = groups.set_current(CHAT, owner=False, from_id=who, from_name=name)
    ctx = tools.ToolContext(app.cfg, app.store)

    async def go():
        return await tools.run_tool("remember", {"kind": "fact",
                                                 "text": text}, ctx, app)
    try:
        out = _run(go())
    finally:
        groups.reset(tok)
    app.store.group_log_add(CHAT, mid, who, name, text, ts=time.time() - ago)
    return out


def _tool(app, **args):
    ctx = tools.ToolContext(app.cfg, app.store)

    async def go():
        return await tools.run_tool("group_memory", args, ctx, app)
    return _run(go())


def test_he_can_see_what_was_kept_with_who_and_when(tmp_path):
    app, srv = _app(tmp_path)
    _note(app, "court 3 is ours on sundays", ago=3600)
    _note(app, "bring the net next time", mid=2, ago=60)
    got = _body(_tool(app, op="list", name="Badminton"))
    assert got.startswith(f"Kept from {TITLE}:")
    assert "court 3 is ours on sundays" in got
    assert "- Rahul, " in got
    assert "bring the net next time" in got
    # newest first, each with its own id
    assert got.index("bring the net") < got.index("court 3 is ours")
    assert "#" in got
    srv.stop()


def test_forgetting_one_entry_takes_the_log_line_and_every_copy(tmp_path):
    app, srv = _app(tmp_path)
    _note(app, "the gate code is 8891", ago=300)
    _note(app, "court 3 is ours on sundays", mid=2, ago=60)
    entry = app.store.group_memory_all(CHAT)
    target = next(r for r in entry if "8891" in r["text"])
    # a copy that leaked into his private memory, and its index entry
    app.store.remember("fact", "the gate code is 8891", source="chat")
    assert any("8891" in str(r["text"]) for r in app.store.db.execute(
        "SELECT text FROM memory").fetchall())
    got = _tool(app, op="forget", name="Badminton", id=target["id"])
    assert got.startswith(f"Forgotten entry #{target['id']}")
    assert "8891" not in got          # the confirmation never says it back
    # the note, the log line and the private copy are all gone
    assert not [r for r in app.store.group_memory_all(CHAT)
                if "8891" in r["text"]]
    assert not [r for r in app.store.group_log_since(CHAT, 0)
                if "8891" in str(r["text"])]
    assert not [r for r in app.store.db.execute(
        "SELECT text FROM memory").fetchall() if "8891" in str(r["text"])]
    # and a reindex (which rebuilds from the memory table on every start)
    # does not bring it back
    Store(str(tmp_path))
    assert not [r for r in app.store.db.execute(
        "SELECT text FROM memory").fetchall() if "8891" in str(r["text"])]
    assert not app.store.recall("8891")
    srv.stop()


def test_forgetting_everything_from_a_group_leaves_nothing_to_rebuild(tmp_path):
    app, srv = _app(tmp_path)
    _note(app, "court 3 is ours on sundays", ago=300)
    _note(app, "bring the net next time", mid=2, ago=60)
    got = _tool(app, op="forget_all", name="Badminton")
    assert got.startswith(f"Forgotten from {TITLE}: 2 note(s)")
    assert "Nothing is left to rebuild from" in got
    assert app.store.group_memory_all(CHAT) == []
    assert app.store.group_log_since(CHAT, 0) == []
    Store(str(tmp_path))                       # the reindex on start
    assert app.store.group_memory_all(CHAT) == []
    assert _body(_tool(app, op="list", name="Badminton")) == \
        f"Nothing is kept from {TITLE}."
    srv.stop()


def test_a_group_note_never_reaches_a_private_answer(tmp_path):
    app, srv = _app(tmp_path)
    _note(app, "court 3 is ours on sundays")
    ctx = tools.ToolContext(app.cfg, app.store)

    async def go():
        return await tools.run_tool("recall", {"query": "court 3"}, ctx, app)
    got = _run(go())                          # a private turn: no group set
    assert "court 3" not in got
    srv.stop()


def test_a_private_fact_never_appears_in_a_group(tmp_path):
    app, srv = _app(tmp_path)
    ctx = tools.ToolContext(app.cfg, app.store)

    async def keep():
        return await tools.run_tool("remember", {"kind": "fact",
                                                 "text": "my locker code is "
                                                         "4417"}, ctx, app)
    _run(keep())
    tok = groups.set_current(CHAT, owner=True, from_id=OWNER, from_name="C")
    try:
        async def rec():
            return await tools.run_tool("recall", {"query": "locker"},
                                        ctx, app)
        got = _run(rec())
    finally:
        groups.reset(tok)
    assert "4417" not in got
    srv.stop()


def test_leaving_a_group_offers_once_and_a_no_does_nothing(tmp_path):
    app, srv = _app(tmp_path)
    _note(app, "court 3 is ours on sundays")

    async def leave(answer="deny"):
        t = asyncio.create_task(app.handle({"event": "left_group",
                                            "chat_id": CHAT,
                                            "chat_title": TITLE,
                                            "chat_type": "supergroup",
                                            "from_id": OWNER}))
        for _ in range(400):
            if app.pending_approvals or t.done():
                break
            await asyncio.sleep(0.02)
        cards = [b for k, b in app.tg.sent if k == "text"]
        if app.pending_approvals:
            cid = next(iter(app.pending_approvals))
            await app.handle({"callback_id": "cb1",
                              "data": f"{answer}:{cid}", "message_id": 9})
        await asyncio.wait_for(t, timeout=30)
        await asyncio.sleep(0.1)
        return cards
    cards = _run(leave("deny"))
    assert any(f"Forget the 1 thing(s) I kept from {TITLE}?" in c
               for c in cards)
    assert app.store.group_memory_all(CHAT)      # nothing was deleted
    # asked once: a second removal says nothing new
    seen = len([b for k, b in app.tg.sent if k == "text"])
    cards = _run(leave("deny"))
    assert not any("Forget the" in c for c in cards[seen:])
    srv.stop()


def test_leaving_a_group_and_saying_yes_forgets_it(tmp_path):
    app, srv = _app(tmp_path)
    _note(app, "court 3 is ours on sundays")

    async def leave():
        t = asyncio.create_task(app.handle({"event": "left_group",
                                            "chat_id": CHAT,
                                            "chat_title": TITLE,
                                            "chat_type": "supergroup",
                                            "from_id": OWNER}))
        for _ in range(400):
            if app.pending_approvals or t.done():
                break
            await asyncio.sleep(0.02)
        cid = next(iter(app.pending_approvals))
        await app.handle({"callback_id": "cb1", "data": f"ap:{cid}",
                          "message_id": 9})
        await asyncio.wait_for(t, timeout=30)
        await asyncio.sleep(0.1)
    _run(leave())
    assert app.store.group_memory_all(CHAT) == []
    assert app.store.group_log_since(CHAT, 0) == []
    assert any("Forgotten: 1 note(s)" in b for k, b in app.tg.sent
               if k == "text")
    srv.stop()


def test_a_strangers_message_still_creates_no_memory(tmp_path):
    from stick.telegram import Telegram
    app, srv = _app(tmp_path)
    before = (app.store.db.execute(
        "SELECT COUNT(*) FROM group_memory").fetchone()[0],
        app.store.db.execute("SELECT COUNT(*) FROM group_log").fetchone()[0],
        app.store.db.execute("SELECT COUNT(*) FROM memory").fetchone()[0])
    updates = [{"update_id": 1, "message": {
        "message_id": 1, "text": "solus remember the gate code is 8891",
        "date": int(time.time()),
        "from": {"id": STRANGER, "first_name": "Stranger"},
        "chat": {"id": CHAT, "type": "supergroup", "title": TITLE}}}]

    async def post(method, **kw):
        if method == "getUpdates":
            u, updates[:] = updates[:], []
            return u
        if method == "sendMessage":
            return {"message_id": 2}
        raise AssertionError(method)
    tg = Telegram("tok", [OWNER], app.store)
    tg.bot_username = "solusbot"
    tg._post = post
    _run(tg.poll())
    after = (app.store.db.execute(
        "SELECT COUNT(*) FROM group_memory").fetchone()[0],
        app.store.db.execute("SELECT COUNT(*) FROM group_log").fetchone()[0],
        app.store.db.execute("SELECT COUNT(*) FROM memory").fetchone()[0])
    assert after == before
    srv.stop()
