"""In a group, who can make it act: only him, unless a named grant exists.

Every mutating path is driven from a group as another member, with the row
counts taken before and after.
"""
import asyncio
import time

from stick import groups, tools
from test_core import make_app

OWNER, RAHUL = 42, 77
CHAT = -1001234
TITLE = "Badminton"


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def _app(tmp_path, script=None):
    app, srv = make_app(tmp_path, {"front": script or [{"content": "ok."}]})
    app.tg.owner_id = OWNER
    groups.enable(app.store, CHAT, title=TITLE, triggers=[RAHUL])
    return app, srv


def _counts(app):
    q = app.store.db.execute

    def n(sql):
        return q(sql).fetchone()[0]
    return {
        "messages": n("SELECT COUNT(*) FROM messages"),
        "tasks": n("SELECT COUNT(*) FROM tasks"),
        "reminders": n("SELECT COUNT(*) FROM reminders"),
        "schedules": n("SELECT COUNT(*) FROM schedules"),
        "memory": n("SELECT COUNT(*) FROM memory"),
        "outbound": n("SELECT COUNT(*) FROM outbound"),
        "group_notes": n("SELECT COUNT(*) FROM group_memory"),
        "files": len(tools.ToolContext(app.cfg, app.store).files),
    }


def _as_member(app, name, args, who=RAHUL):
    ctx = tools.ToolContext(app.cfg, app.store)
    tok = groups.set_current(CHAT, owner=False, from_id=who, from_name="Rahul")

    async def go():
        return await tools.run_tool(name, args, ctx, app)
    try:
        return _run(go())
    finally:
        groups.reset(tok)


MUTATING = [
    ("send_person", {"name": "Suresh", "words": "running late"}),
    ("shell", {"command": "touch /tmp/should-not-exist"}),
    ("write_file", {"path": "/tmp/nope.txt", "content": "x"}),
    ("execute_code", {"code": "print(1)"}),
    ("set_reminder", {"text": "book the court", "when": "in 2 hours"}),
    ("schedule_task", {"text": "check the scores", "when": "in 30 minutes"}),
    ("delegate_task", {"title": "t", "brief": "b"}),
    ("use_toolsets", {"enable": ["shell"]}),
    ("request_secret", {"name": "bank"}),
    ("forget", {"query": "the gate code"}),
]


def test_every_mutating_path_refuses_a_member_and_changes_nothing(tmp_path):
    app, srv = _app(tmp_path)
    before = _counts(app)
    for name, args in MUTATING:
        got = _as_member(app, name, args)
        assert got.startswith("refused:"), (name, got)
        # either refusal is the point: it will not act from here, and a
        # forget is refused as his private record rather than as an action
        assert ("I won't do that from here" in got
                or "his private record" in got), (name, got)
    after = _counts(app)
    assert after == before
    assert app.tg.outbound == []          # nothing was sent to anyone
    srv.stop()


def test_being_allowed_to_trigger_grants_nothing(tmp_path):
    app, srv = _app(tmp_path)
    row = app.store.group_get(CHAT)
    assert groups.may_trigger(row, RAHUL)          # may talk to it
    assert not groups.act_granted(row, RAHUL)      # may not act
    assert not groups.may_change_state(app.store, CHAT, RAHUL, OWNER)
    got = _as_member(app, "shell", {"command": "ls"})
    assert got.startswith("refused:")
    srv.stop()


def test_a_named_grant_is_what_allows_it_and_only_then(tmp_path):
    app, srv = _app(tmp_path)
    groups.grant_act(app.store, CHAT, [RAHUL])
    assert groups.may_change_state(app.store, CHAT, RAHUL, OWNER)
    # a different member is still refused: a grant names people
    other = _as_member(app, "shell", {"command": "ls"}, who=999)
    assert other.startswith("refused:")
    # and the granted member's call is not refused by the group guard: the
    # note lands in this group's own memory
    got = _as_member(app, "remember", {"kind": "fact",
                                       "text": "court 3 is booked"})
    assert not got.startswith("refused:"), got
    assert [r["text"] for r in app.store.group_memory_all(CHAT)] == \
        ["court 3 is booked"]
    srv.stop()


def test_his_own_request_in_a_group_still_acts(tmp_path):
    app, srv = _app(tmp_path)
    ctx = tools.ToolContext(app.cfg, app.store)
    tok = groups.set_current(CHAT, owner=True, from_id=OWNER, from_name="C")

    async def go():
        return await tools.run_tool("remember",
                                    {"kind": "fact",
                                     "text": "the net is in the car"}, ctx,
                                    app)
    try:
        got = _run(go())
    finally:
        groups.reset(tok)
    assert not got.startswith("refused:"), got
    assert [r["text"] for r in app.store.group_memory_all(CHAT)] == \
        ["the net is in the car"]
    srv.stop()


def test_a_member_cannot_answer_his_card_by_typing_or_tapping(tmp_path):
    app, srv = _app(tmp_path, [{"content": "ok."}])
    pend = {"event": asyncio.Event(), "granted": False, "answered": False,
            "summary": "send Suresh the invoice", "expires": time.time() + 600}
    app.pending_approvals[777] = pend

    async def typed():
        await app.handle({"text": "yes", "message_id": 1, "chat_id": CHAT,
                          "chat_type": "supergroup", "from_id": RAHUL,
                          "from_name": "Rahul", "mentioned": True})
        await asyncio.sleep(0.2)

    async def tapped():
        await app.handle({"callback_id": "cb1", "data": "ap:777",
                          "message_id": 2, "chat_id": CHAT,
                          "chat_type": "supergroup", "from_id": RAHUL})
        await asyncio.sleep(0.1)
    _run(typed())
    assert not pend["granted"] and not pend["event"].is_set()
    _run(tapped())
    assert not pend["granted"] and not pend["event"].is_set()
    srv.stop()


def test_a_member_asking_it_to_send_gets_a_conversational_no(tmp_path):
    app, srv = _app(tmp_path, [
        {"tool_calls": [("send_person", {"name": "Suresh",
                                         "words": "running late"})]},
        {"content": "I can't send that from here - only the owner can."},
    ])
    before = _counts(app)

    async def go():
        await app.handle({"text": "solus tell Suresh I'll be late",
                          "message_id": 1, "chat_id": CHAT,
                          "chat_title": TITLE, "chat_type": "supergroup",
                          "from_id": RAHUL, "from_name": "Rahul",
                          "mentioned": True})
        await asyncio.sleep(0.4)
    _run(go())
    after = _counts(app)
    assert app.tg.outbound == []                     # nothing was sent
    assert after["outbound"] == before["outbound"] == 0
    assert after["tasks"] == before["tasks"]
    assert after["reminders"] == before["reminders"]
    # the turn itself is recorded in the group's own session, not his chat
    assert app.store.db.execute(
        "SELECT COUNT(*) FROM messages WHERE session = 'chat'").fetchone()[0] \
        == before["messages"]
    assert any("can't send that from here" in b for k, b in app.tg.sent
               if k == "text")
    srv.stop()
