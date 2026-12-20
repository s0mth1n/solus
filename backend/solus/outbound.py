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
  the channel  a registry. Telegram and WhatsApp are the entries; an email
               entry is added with register() and neither the card nor the
               ledger changes. WhatsApp was the hole (row 74, main 12-17):
               the transport could always send to a number, and the registry
               could not name one, so send_person refused everyone there.

Nothing here invents a recipient: a name that matches two people is a
question, and a name with no record is not a person.
"""
from __future__ import annotations

import time


class AddressNotUsable(RuntimeError):
    """A stored address the channel cannot use, said in his terms.

    `str()` is the sentence he reads, and it names what is wrong with the
    record. `raw` is what the transport's own parse said - the class name and
    the parser's wording - which belongs in the ledger row and the trace
    rather than in a sentence relayed to him (20 Dec, #317).
    """

    def __init__(self, sentence: str, raw: str = ""):
        super().__init__(sentence)
        self.raw = raw or sentence


async def _telegram(app, address: str, words: str):
    """Telegram is the one running gateway in this build."""
    try:
        chat = int(address)
    except (TypeError, ValueError) as e:
        # A chat id that is not a number is a fault in the record. "invalid
        # literal for int() with base 10" is a class of error, not something
        # he can act on, and a model relaying the tool result puts it in his
        # chat (20 Dec, #317). The parse error's own words go to the ledger.
        raise AddressNotUsable(
            f"{address!r} is not a Telegram chat id",
            raw=str(e)) from None
    return await app.tg.send_to(chat, words)


def _field(person, key: str) -> str:
    """One field off a person record, whether it is a dict (what people.find
    hands back) or a sqlite3.Row (what a SELECT hands back). A Row has no
    .get, and the telegram entry used to be skipped in silence for one, so a
    person with both a chat id and a number fell through to the wrong
    channel."""
    p = person or {}
    try:
        return str(p.get(key) or "")
    except AttributeError:
        try:
            return str(p[key] or "") if key in p.keys() else ""
        except (KeyError, TypeError):
            return ""


def _wa_digits(person) -> str:
    """The number on their record, digits only. A number is stored as digits
    when it is given (store.people_set_phone), and normalised again here so a
    record written by any other path still addresses the same person."""
    return "".join(ch for ch in _field(person, "wa_phone")
                   if ch.isdigit())[:15]


async def _whatsapp(app, address: str, words: str):
    """WhatsApp reaches a NUMBER, not a chat.

    The transport already sends to whatever WA_TO holds for the length of one
    call - that is how an inbound reply answers the number it came from - so a
    send to another person is that same mechanism, set around this one call and
    reset after it. Nothing about the owner's own chat changes.
    """
    wa = getattr(app, "wa", None)
    if wa is None:
        raise RuntimeError("WhatsApp is not set up on this box")
    from .whatsapp import WA_TO
    token = WA_TO.set(str(address))
    try:
        return await wa.send(words)
    finally:
        WA_TO.reset(token)


CHANNELS: dict[str, dict] = {
    "telegram": {
        "name": "Telegram",
        "address": lambda person: _field(person, "tg_chat_id"),
        "why_not": "no Telegram chat on their record, so they have not "
                   "started the bot",
        "send": _telegram,
    },
    "whatsapp": {
        "name": "WhatsApp",
        "address": _wa_digits,
        "why_not": "no WhatsApp number on their record, so nothing can be "
                   "sent to them there",
        "send": _whatsapp,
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
