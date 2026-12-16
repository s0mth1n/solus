"""Sending something to another person: his words, his tap, the ledger.

Solus could only talk to him. This is the other direction, and it is built so
that nothing leaves without him seeing it first:

  the card     the exact words, the recipient named, and the channel named.
               No card is shown at all when there is no channel that can
               reach that person - a card offering a channel it cannot use
               is a lie with a button on it.
  the words    his, not ours. Whatever Solus had to add is said on the card,
               in the head sentence, so he approves the words he is sending.
  the ledger   every attempt is a row: sent, denied or failed, with the
               reason. "Did I tell Suresh" is answered from these rows, and
               a failed send never reads as a sent one.
  the channel  a registry. Telegram is the only entry today; an email entry
               is added with register() and neither the card nor the ledger
               changes.

Nothing here invents a recipient: a name that matches two people is a
question, and a name with no record is not a person.
"""
from __future__ import annotations

import time


async def _telegram(app, address: str, words: str):
    """Telegram is the one running gateway in this build."""
    return await app.tg.send_to(int(address), words)


CHANNELS: dict[str, dict] = {
    "telegram": {
        "name": "Telegram",
        "address": lambda person: str(person.get("tg_chat_id") or ""),
        "why_not": "no Telegram chat on their record, so they have not "
                   "started the bot",
        "send": _telegram,
    },
}


def register(key: str, name: str, address, send, why_not: str = "") -> None:
    """Add a channel (email over SMTP is the next one). The card and the
    ledger read this registry and nothing else."""
    CHANNELS[str(key)] = {"name": name, "address": address, "send": send,
                          "why_not": why_not}


def channel_for(person: dict) -> tuple[str, str, str]:
    """(channel key, the address, the channel's name) for this person, or
    ("", why, "") when nothing here can reach them."""
    reasons = []
    for key, ch in CHANNELS.items():
        try:
            addr = str(ch["address"](person or "") or "").strip()
        except Exception:
            addr = ""
        if addr:
            return key, addr, str(ch.get("name") or key)
        if ch.get("why_not"):
            reasons.append(str(ch["why_not"]))
    return "", "; ".join(reasons) or "no channel can reach them", ""


def card_head(name: str, channel_name: str, added: str = "") -> str:
    """The one line above the exact words: who, where, and what Solus added."""
    head = f"Send this to {name} on {channel_name}?"
    added = " ".join(str(added or "").split())
    if added:
        head += f" I added: {added}"
    return head


def ledger_add(store, person: dict, channel: str, words: str, status: str,
               added: str = "", error: str = "", card_id: str = "",
               message_id: str = "", address: str = "") -> int:
    """One attempt, whatever happened to it."""
    return store.outbound_add(
        person_id=int((person or {}).get("id") or 0),
        name=str((person or {}).get("name") or ""),
        channel=channel, address=address, words=words, added=added,
        status=status, error=error, card_id=card_id, message_id=message_id)


async def deliver(app, channel: str, address: str, words: str):
    """Hand the words to the channel. A channel that cannot send raises, and
    the caller turns that into a line that says why."""
    ch = CHANNELS.get(str(channel))
    if not ch:
        raise RuntimeError(f"no {channel} channel")
    return await ch["send"](app, address, words)
