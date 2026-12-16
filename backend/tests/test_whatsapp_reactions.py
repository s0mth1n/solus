"""Reactions on WhatsApp, both directions.

The channel's react() was a no-op with a comment saying Cloud API has no
tapback. It does: one POST /messages with type "reaction" (12-17).
"""

import asyncio

from test_whatsapp import creds
from solus import whatsapp as W
from solus.store import Store


def _ch(tmp_path, response):
    ch = W.WhatsApp(creds(), Store(str(tmp_path)))
    ch.to = "REDACTED"
    sent = []

    async def post(payload):
        sent.append(payload)
        return response
    ch._post = post
    return ch, sent


def test_the_app_can_react_to_a_message_of_his(tmp_path):
    ch, sent = _ch(tmp_path, {"messages": [{"id": "wamid.X"}]})
    asyncio.run(ch.react("wamid.HIS", "👍"))
    assert sent, "nothing was sent"
    assert sent[0]["type"] == "reaction", sent[0]
    assert sent[0]["reaction"] == {"message_id": "wamid.HIS", "emoji": "👍"}


def test_an_empty_emoji_removes_the_reaction(tmp_path):
    ch, sent = _ch(tmp_path, {"messages": [{"id": "wamid.X"}]})
    asyncio.run(ch.react("wamid.HIS", ""))
    assert sent and sent[0]["reaction"]["emoji"] == "", sent


def test_a_failed_reaction_is_said_not_swallowed(tmp_path, capsys):
    """A cosmetic failure that is invisible hid a real bug on the other door
    once, so it is printed rather than passed over."""
    ch, _sent = _ch(tmp_path, {})          # 200, no wamid
    asyncio.run(ch.react("wamid.HIS", "👍"))
    assert "unconfirmed" in capsys.readouterr().out


def test_his_reaction_on_our_message_is_not_a_turn_but_is_not_lost(tmp_path):
    """A tapback is not something to answer, so it stays out of the turn
    path; the payload shape is what inbound would have to read if we ever
    surface it."""
    ch, _sent = _ch(tmp_path, {"messages": [{"id": "wamid.X"}]})
    payload = {"entry": [{"changes": [{"value": {"messages": [
        {"from": "REDACTED", "id": "wamid.1", "type": "reaction",
         "reaction": {"message_id": "wamid.OURS", "emoji": "❤️"}}]}}]}]}
    assert ch.inbound(payload) == []
