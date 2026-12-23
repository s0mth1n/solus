"""A proactive notice reaches every allowed account that has ever spoken.

Reproduction of the live failure on the VPS (main 12-16): with two allowed
ids, owner_id is the first one, Telegram only learned the chat id from a
message sent by owner_id, and his messages came from the second id. So
tg_chat_id was never stored, chat_id stayed None, and the boot notice said
it was sent while nothing left the box.
"""
import asyncio

from stick.store import Store
from stick.telegram import Telegram


def _tg(tmp_path, ids):
    return Telegram("token", ids, Store(str(tmp_path)))


def test_a_proactive_notice_reaches_every_allowed_account_that_has_a_chat(tmp_path):
    tg = _tg(tmp_path, [111, 222])
    # both accounts have messaged the bot at some point
    tg.remember_chat(111, 111)
    tg.remember_chat(222, 222)
    assert tg.known_chats() == [111, 222]

    seen = []

    async def fake_send(text, reply_to=None, **kw):
        seen.append(tg.chat_id)
        return 1

    tg.send = fake_send
    tg.chat_id = 222                       # whatever the turn was using
    sent = asyncio.run(tg.send_proactive("I was down for 6 minutes."))
    assert sent == 2
    assert seen == [111, 222]
    # the fan-out leaves the client on the chat it started on
    assert tg.chat_id == 222


def test_the_primary_chat_is_restored_from_the_stored_map(tmp_path):
    first = _tg(tmp_path, [111, 222])
    first.remember_chat(222, 222)          # only the second account spoke
    again = _tg(tmp_path, [111, 222])      # a fresh process, same data dir
    assert again.chat_id == 222
    assert again.known_chats() == [222]


def test_nobody_has_spoken_means_no_notice_is_invented(tmp_path):
    tg = _tg(tmp_path, [111, 222])
    assert tg.known_chats() == []
    assert asyncio.run(tg.send_proactive("I was down for 6 minutes.")) == 0
