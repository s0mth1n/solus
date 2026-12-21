"""A group he is not in: it does nothing there, says so once, and leaves by
his word.
"""
import asyncio
import time

from solus import groups, tools
from solus.telegram import Telegram
from test_core import make_app

OWNER, RAHUL, STRANGER = 42, 77, 99
CHAT = -1005555
TITLE = "Random group"


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def _app(tmp_path, script=None):
    app, srv = make_app(tmp_path, {"front": script or [{"content": "ok."}]})
    app.tg.owner_id = OWNER
    app.cfg.burst_debounce = 0.0
    app.cfg.chain_hold = 0.0
    return app, srv


def _counts(app):
    q = app.store.db.execute

    def n(sql):
        return q(sql).fetchone()[0]
    return {"memory": n("SELECT COUNT(*) FROM memory"),
            "group_notes": n("SELECT COUNT(*) FROM group_memory"),
            "group_log": n("SELECT COUNT(*) FROM group_log"),
            "messages": n("SELECT COUNT(*) FROM messages"),
            "tasks": n("SELECT COUNT(*) FROM tasks"),
            "outbound": n("SELECT COUNT(*) FROM outbound")}


def _poll(app, updates):
    """Drive updates through the real transport."""
    async def post(method, **kw):
        if method == "getUpdates":
            u, updates[:] = updates[:], []
            return u
        if method == "leaveChat":
            return True
        if method == "sendMessage":
            return {"message_id": 9}
        raise AssertionError(method)
    tg = Telegram("tok", [OWNER], app.store)
    tg.bot_username = "solusbot"
    tg._post = post
    items = _run(tg.poll())

    async def go():
        for it in items:
            await app.handle(it)
            await asyncio.sleep(0.3)
    _run(go())
    return items


def _joined(uid=STRANGER, name="Ann"):
    return [{"update_id": 1, "my_chat_member": {
        "chat": {"id": CHAT, "type": "supergroup", "title": TITLE},
        "from": {"id": uid, "first_name": name},
        "new_chat_member": {"status": "member"},
        "old_chat_member": {"status": "left"}}}]


def _msg(text, uid=RAHUL, name="Rahul", mid=2, mention=True):
    return {"update_id": mid, "message": {
        "message_id": mid, "text": text, "date": int(time.time()),
        "from": {"id": uid, "first_name": name},
        "chat": {"id": CHAT, "type": "supergroup", "title": TITLE}}}


def test_being_added_by_someone_else_tells_him_once_and_keeps_silent(tmp_path):
    app, srv = _app(tmp_path, [{"content": "should never be asked"}])
    _poll(app, _joined())
    row = app.store.group_get(CHAT)
    assert row["owner_present"] == 0
    assert row["invited_by"] == STRANGER
    assert row["told_at"]                      # told once
    told = [b for k, b in app.tg.sent if k == "text"]
    assert len(told) == 1
    assert f'I was added to "{TITLE}" by Ann' in told[0]
    assert "you are not in it" in told[0]
    assert f'leave {TITLE}' in told[0]
    # a second notice never comes
    _poll(app, [dict(_joined()[0], update_id=2)])
    assert len([b for k, b in app.tg.sent if k == "text"]) == 1
    srv.stop()


def test_nothing_happens_there_for_anyone(tmp_path):
    app, srv = _app(tmp_path, [{"content": "should never be asked"}])
    _poll(app, _joined())
    before = _counts(app)
    # a member asks it to do three things, and it is addressed directly
    _poll(app, [_msg("solus remember the gate code is 8891", mid=2),
                _msg("solus what did I miss here", mid=3),
                _msg("solus tell Suresh I'll be late", mid=4)])
    after = _counts(app)
    assert after == before
    assert not [b for k, b in app.tg.sent if k == "text"][1:]
    assert app.store.group_memory_all(CHAT) == []
    assert app.store.group_log_since(CHAT, 0) == []
    srv.stop()


def test_his_word_leaves_it_and_afterwards_it_stays_silent(tmp_path):
    app, srv = _app(tmp_path, [{"content": "should never be asked"}])
    _poll(app, _joined())
    ctx = tools.ToolContext(app.cfg, app.store)
    state = _run(tools.run_tool("group_state", {"op": "list"}, ctx, app))
    assert f"{TITLE}: he is not in it (Ann added me)" in state
    assert f"leave {TITLE}" in state
    got = _run(tools.run_tool("group_state", {"op": "leave",
                                              "name": TITLE}, ctx, app))
    assert got == f"Left {TITLE}. Nothing was kept from it."
    row = app.store.group_get(CHAT)
    assert row["left_at"] and not row["enabled"]
    # and it does nothing there afterwards either
    before = _counts(app)
    _poll(app, [_msg("solus remember the gate code is 8891", mid=5)])
    assert _counts(app) == before
    srv.stop()


def test_a_group_he_is_in_but_has_not_enabled_says_why(tmp_path):
    app, srv = _app(tmp_path, [{"content": "should never be asked"}])
    # he speaks there: that makes it his, and still off
    _poll(app, [_msg("hello all", uid=OWNER, name="Tester", mid=1)])
    row = app.store.group_get(CHAT)
    assert row["owner_present"] == 1 and not row["enabled"]
    ctx = tools.ToolContext(app.cfg, app.store)
    state = _run(tools.run_tool("group_state", {"op": "list"}, ctx, app))
    assert "off. He has not enabled it" in state
    # a member's request there is still silence, not an answer
    before = _counts(app)
    _poll(app, [_msg("solus what did I miss", mid=2)])
    assert _counts(app) == before
    srv.stop()


def test_a_member_cannot_make_it_leave(tmp_path):
    app, srv = _app(tmp_path)
    _poll(app, _joined())
    ctx = tools.ToolContext(app.cfg, app.store)
    tok = groups.set_current(CHAT, owner=False, from_id=RAHUL,
                             from_name="Rahul")
    try:
        async def go():
            return await tools.run_tool("group_state",
                                        {"op": "leave", "name": TITLE},
                                        ctx, app)
        got = _run(go())
    finally:
        groups.reset(tok)
    assert got.startswith("refused:")
    assert not app.store.group_get(CHAT)["left_at"]
    srv.stop()
