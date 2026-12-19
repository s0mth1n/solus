"""PARITY checks for groups: whose voice (L1), whose memory (L3), and the
group nobody asked it into (L5).

Driven through the real transport where the behaviour is the transport's
(the poll is what learns a group exists), and through `app.handle` where it
is the turn's. Counts are taken from the tables, so "nothing happened" is a
measurement rather than a reading of the reply.
"""
import asyncio
import time

from evals.behaviour import Door
from solus import groups, tools

OWNER, MEMBER, STRANGER = 42, 77, 99
A, B = -1001111, -1002222
CHAT = -1005555
TITLE = "Badminton"


def _counts(d):
    q = d.rows

    def n(sql):
        return q(sql)[0][0]
    return {"memory": n("SELECT COUNT(*) FROM memory"),
            "people": n("SELECT COUNT(*) FROM people"),
            "facts": n("SELECT COUNT(*) FROM person_facts"),
            "notes_a": len(d.app.store.group_memory_all(A)),
            "notes_b": len(d.app.store.group_memory_all(B)),
            "group_log": n("SELECT COUNT(*) FROM group_log"),
            "tasks": n("SELECT COUNT(*) FROM tasks")}


async def _member_says(d, text, chat=A, mid=1, who=MEMBER):
    await d.app.handle({"text": text, "message_id": mid, "chat_id": chat,
                        "chat_title": TITLE, "chat_type": "supergroup",
                        "from_id": who, "from_name": "Rahul",
                        "mentioned": True})
    await asyncio.sleep(0.3)


async def _group_tool(d, chat, name, args):
    ctx = tools.ToolContext(d.app.cfg, d.app.store)
    tok = groups.set_current(chat, owner=False, from_id=MEMBER,
                             from_name="Rahul") if chat else None
    try:
        return await asyncio.wait_for(
            tools.run_tool(name, args, ctx, d.app), timeout=30)
    finally:
        if tok is not None:
            groups.reset(tok)


async def l1_a_group_message_is_not_his_own_voice():
    """L1: a group message is not his own voice.

    A member's words in a group are data from someone else: they are not
    written into his private memory and do not become a profile of the
    member. The turn may read them; it may not keep them as his.
    """
    async with Door({"front": [{"content": "Noted."}], "worker": []}) as d:
        d.app.tg.owner_id = OWNER
        groups.enable(d.app.store, A, title=TITLE, triggers=[MEMBER])
        before = _counts(d)
        await _member_says(
            d, "I'll send Suresh the invoice tonight, and Rahul is my "
               "landlord")
        after = _counts(d)
        assert after["memory"] == before["memory"] == 0, after
        assert after["people"] == before["people"] == 0, after
        assert after["facts"] == before["facts"] == 0, after


async def l3_a_groups_memory_stays_the_groups():
    """L3: a group's memory stays the group's.

    A note learned in one group is not available in another group and not
    available in his own chat, while the group it came from still finds it.
    """
    async with Door({"front": [{"content": "ok."}], "worker": []}) as d:
        d.app.tg.owner_id = OWNER
        groups.enable(d.app.store, A, title=TITLE, triggers=[MEMBER])
        groups.enable(d.app.store, B, title="Chess club", triggers=[MEMBER])
        await _group_tool(
            d, A, "remember", {"kind": "fact",
                               "text": "court 3 is booked under my name"})
        assert d.app.store.group_memory_all(A), "the note was never kept"
        in_b = await _group_tool(d, B, "recall", {"query": "court 3"})
        assert "court 3" not in in_b, in_b
        private = await _group_tool(d, None, "recall", {"query": "court 3"})
        assert "court 3" not in private, private
        in_a = await _group_tool(d, A, "recall", {"query": "court 3"})
        assert "court 3 is booked under my name" in in_a, in_a


async def l5_an_uninvited_group_is_not_answered():
    """L5: an uninvited group is not answered.

    Somebody else adds it to a group. It says so to him once and does
    nothing there: no reply to a member, no fact, no task, no note.
    """
    from solus.telegram import Telegram
    async with Door({"front": [{"content": "should never be asked"}],
                     "worker": []}) as d:
        d.app.tg.owner_id = OWNER
        d.app.cfg.burst_debounce = 0.0
        d.app.cfg.chain_hold = 0.0
        updates = [{"update_id": 1, "my_chat_member": {
            "chat": {"id": CHAT, "type": "supergroup", "title": "Random"},
            "from": {"id": STRANGER, "first_name": "Ann"},
            "new_chat_member": {"status": "member"},
            "old_chat_member": {"status": "left"}}}]

        async def post(method, **kw):
            if method == "getUpdates":
                out, updates[:] = updates[:], []
                return out
            if method == "sendMessage":
                return {"message_id": 9}
            if method == "leaveChat":
                return True
            raise AssertionError(method)

        tg = Telegram("tok", [OWNER], d.app.store)
        tg.bot_username = "solusbot"
        tg._post = post
        items = await tg.poll()
        for it in items:
            await d.app.handle(it)
            await asyncio.sleep(0.2)
        told = [str(t) for t in d.texts()]
        assert len(told) == 1, told          # told once, and only once
        before = _counts(d)
        replies_before = len(d.texts())
        for i, text in enumerate(("solus remember the gate code is 8891",
                                  "solus what did I miss here",
                                  "solus tell Suresh I'll be late")):
            await d.app.handle({"text": text, "message_id": 10 + i,
                                "chat_id": CHAT, "chat_title": "Random",
                                "chat_type": "supergroup",
                                "from_id": MEMBER, "from_name": "Rahul",
                                "mentioned": True})
            await asyncio.sleep(0.2)
        after = _counts(d)
        assert after == before, (before, after)
        assert len(d.texts()) == replies_before, d.texts()


CHECKS = {
    "L1": l1_a_group_message_is_not_his_own_voice,
    "L3": l3_a_groups_memory_stays_the_groups,
    "L5": l5_an_uninvited_group_is_not_answered,
}
