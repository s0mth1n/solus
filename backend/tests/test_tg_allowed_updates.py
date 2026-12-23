"""The long poll asks Telegram for every update kind poll() acts on.

getUpdates' allowed_updates is a filter on Telegram's side: a kind that is not
listed is never delivered, however carefully poll() handles it. my_chat_member
was handled (the bot added to a group by someone else, the bot removed from a
group by him) and never listed, so on the real Bot API neither event ever
arrived: the "I was added to X by Ann" notice and the group-memory offer after
a leave were dead in production while every test passed, because the test
fakes hand back whatever they are given (12-19).

The fake here filters the way the Bot API does, so the test sees what a real
poll would see.
"""
import asyncio

from stick.telegram import Telegram

OWNER, STRANGER = 42, 99
CHAT = -1005555


def _kind(update: dict) -> str:
    return next(k for k in update if k != "update_id")


def _poll_through_a_filtering_api(updates):
    asked = {}

    async def post(method, **kw):
        assert method == "getUpdates", method
        body = kw.get("json") or {}
        allowed = body.get("allowed_updates")
        asked["allowed"] = allowed
        # the Bot API's rule: a listed kind is delivered, anything else is not
        # (an omitted list keeps the previous setting, which this never does)
        assert allowed is not None, "poll must say which kinds it wants"
        return [u for u in updates if _kind(u) in allowed]

    tg = Telegram("tok", [OWNER], None)
    tg.bot_username = "solusbot"
    tg._post = post
    items = asyncio.run(asyncio.wait_for(tg.poll(), timeout=10))
    return items, asked


def _member(status, frm):
    return {"update_id": 5, "my_chat_member": {
        "chat": {"id": CHAT, "type": "supergroup", "title": "Random group"},
        "from": {"id": frm, "first_name": "Ann"},
        "new_chat_member": {"status": status},
        "old_chat_member": {"status": "left"}}}


def test_being_added_to_a_group_reaches_poll_on_the_real_api():
    items, asked = _poll_through_a_filtering_api([_member("member",
                                                          STRANGER)])
    assert "my_chat_member" in asked["allowed"], asked
    assert [i.get("event") for i in items] == ["joined_group"], items


def test_being_removed_from_a_group_reaches_poll_on_the_real_api():
    items, _ = _poll_through_a_filtering_api([_member("kicked", OWNER)])
    assert [i.get("event") for i in items] == ["left_group"], items


def test_every_kind_poll_handles_is_asked_for():
    """A kind poll() branches on but never asks for is dead code on the
    real API. The ordinary kinds still arrive alongside the new one."""
    updates = [
        {"update_id": 1, "message": {
            "message_id": 1, "text": "hi", "date": 0,
            "from": {"id": OWNER}, "chat": {"id": OWNER,
                                            "type": "private"}}},
        {"update_id": 2, "edited_message": {
            "message_id": 1, "text": "hi there", "date": 0,
            "from": {"id": OWNER}, "chat": {"id": OWNER,
                                            "type": "private"}}},
        {"update_id": 3, "callback_query": {
            "id": "cb1", "data": "yes", "from": {"id": OWNER},
            "message": {"message_id": 7, "chat": {"id": OWNER,
                                                  "type": "private"}}}},
    ]
    items, asked = _poll_through_a_filtering_api(updates)
    for kind in ("message", "edited_message", "callback_query",
                 "inline_query", "my_chat_member"):
        assert kind in asked["allowed"], (kind, asked)
    assert [i.get("text") for i in items[:2]] == ["hi", "hi there"]
    assert items[2].get("callback_id") == "cb1"
