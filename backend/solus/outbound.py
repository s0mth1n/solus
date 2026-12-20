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


async def _telegram(app, address: str, words: str):
    """Telegram is the one running gateway in this build."""
    return await app.tg.send_to(int(address), words)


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


def _telegram_messages(text: str) -> int:
    """How many Telegram messages send_to will use for these words.

    The transport's own splitter, called rather than reimplemented: a card
    that promised two messages over a transport that sends three is a number
    he cannot check, which is the complaint in #331 (12-20).
    """
    from .telegram import _split
    return max(1, len(_split(str(text or ""))))


def _whatsapp_messages(text: str) -> int:
    """How many WhatsApp messages its send will use for these words.

    WhatsApp's own splitter and its own limit, for the same reason the
    Telegram count comes from Telegram's: a card that said "one message"
    over a transport that sends two is the number he cannot check, which is
    the complaint in #331. Nothing here special-cases a channel; each entry
    in the registry answers for itself.
    """
    from .msgshape import split as _shape_split
    from .whatsapp import TEXT_LIMIT
    return max(1, len(_shape_split(str(text or ""), TEXT_LIMIT)))


def _telegram_carries() -> int:
    """The most messages one send_to call will carry.

    Past this the tail is left behind in silence (telegram.send_to takes the
    first burst and drops the rest), so a message this long is refused with
    the file route instead of arriving in pieces with an end missing.
    """
    from .telegram import MAX_CHUNKS
    return max(1, int(MAX_CHUNKS))
def _telegram_is_him(app, person: dict) -> bool:
    """Whether a send here would land in his own chat, on Telegram.

    Two answers, because the transport has two: the chat his replies go to
    (the conversation the words would appear in) and the owner id behind it.
    A record with no chat id is not him by this test, and nothing changes.
    """
    tg = getattr(app, "tg", None)
    try:
        who = int(str(_field(person, "tg_chat_id")).strip())
    except (TypeError, ValueError):
        return False
    for mine in (getattr(tg, "chat_id", None), getattr(tg, "owner_id", None)):
        try:
            if mine is not None and int(mine) == who:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _whatsapp_is_him(app, person: dict) -> bool:
    """Whether a send here would land in his own chat, on WhatsApp.

    ONE ALLOWED NUMBER IS THE OWNER; anything else is a no (#357 review).
    Not `to`, which whatsapp.py defines as the number that LAST wrote: with a
    second allowed number, a send to that person after they message the bot
    would read as him and land in his chat. And not the first entry either:
    that is a position, so a list with his number second would answer yes for
    the number listed first, deterministically. The rule for this function is
    that anything doubtful is a no, and a no only costs a card - a wrong yes
    puts someone else's message in his conversation.
    """
    wa = getattr(app, "wa", None)
    allowed = ["".join(ch for ch in str(n) if ch.isdigit())[:15]
               for n in (getattr(getattr(wa, "creds", None), "allowed", None)
                         or [])]
    allowed = [n for n in allowed if n]
    if len(allowed) != 1:
        return False
    return _wa_digits(person) == allowed[0]


def is_him(app, channel: str, person: dict) -> bool:
    """Whether this send would put the words in the chat he is already in.

    A message to himself is not a send: it is the reply he is reading, and a
    card asking him to approve it is the ceremony #356 is about. The registry
    answers per channel, so a channel that cannot tell says no and nothing
    changes there. A wrong yes would refuse a real send, so anything doubtful
    is a no.
    """
    ch = CHANNELS.get(str(channel)) or {}
    fn = ch.get("is_him")
    if fn is None:
        return False
    try:
        return bool(fn(app, person))
    except Exception:      # noqa: BLE001 - doubt is not a refusal
        return False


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
        # the count the card states and the cap it refuses past (#331)
        "chunks": _telegram_messages,
        "max_chunks": _telegram_carries,
        "is_him": _telegram_is_him,
    },
    "whatsapp": {
        "name": "WhatsApp",
        "address": _wa_digits,
        "why_not": "no WhatsApp number on their record, so nothing can be "
                   "sent to them there",
        "send": _whatsapp,
        # no "max_chunks": its send posts every chunk it splits into, so
        # nothing is refused for length on this channel
        "chunks": _whatsapp_messages,
        "is_him": _whatsapp_is_him,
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


def messages_for(channel: str, words: str) -> tuple[int, int]:
    """(the messages this send takes, the most one send will carry).

    A channel with no splitter carries the words as one message: nothing here
    can say what it would take, and a guessed number on a card is exactly the
    unaccountable figure #331 is about. The caller compares the two and
    refuses a send the channel cannot finish.
    """
    ch = CHANNELS.get(str(channel)) or {}
    count, cap = ch.get("chunks"), ch.get("max_chunks")
    if count is None:
        return 1, 1
    try:
        n = max(1, int(count(str(words or ""))))
        # a channel that declares no cap carries every chunk it splits into,
        # so nothing is refused for length there
        return n, (max(1, int(cap())) if cap else n)
    except Exception:      # noqa: BLE001 - a count is never worth a raise
        return 1, 1


async def deliver(app, channel: str, address: str, words: str):
    """Hand the words to the channel. A channel that cannot send raises, and
    the caller turns that into a line that says why."""
    ch = CHANNELS.get(str(channel))
    if not ch:
        raise RuntimeError(f"no {channel} channel")
    return await ch["send"](app, address, words)


def failed(name: str, channel: str, why: str, err: str) -> str:
    """What a failed send to a person says.

    A failed send is not always a send that never left (#245). The transport
    already knows when it does not know - telegram.may_have_landed is true for
    a timeout, a reset and anything it cannot recognise, and false only for a
    failure that provably never opened a connection or was refused outright -
    and it writes that doubt onto the delivery row. The tool result did not
    read it: it said "Nothing was sent" and offered a retry, over a request
    that may already be at the other end. That sentence is an instruction to
    send it again, and the person gets it twice.

    One composer, so every place that has to say this says the same thing.
    """
    from . import telegram as _tg
    head = f"error: could not send to {name} on {channel}: {why}"
    if _tg.may_have_landed(err):
        return (head + ". Part or all of it " + DOUBT + ", so do not send it "
                "again until he has heard this and asked for it. Tell him "
                "that.")
    return (head + ". Nothing was sent. Tell him, and say retry if he wants "
            "it tried again.")


#: The words a send in doubt carries, and the one test of them, kept together
#: so a caller cannot write the sentence without the test reading it.
DOUBT = "may already be there"


def in_doubt(said: str) -> bool:
    """Whether this sentence is the one a send in doubt produces."""
    return DOUBT in str(said or "")
