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
  the failure  a send that did not go says what is wrong out there, in the
               channel's own words about the world - never the class of the
               exception that noticed it, which is the ledger row's and the
               trace's (#93).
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


class SendFailed(Exception):
    """A send that did not go, in the words of what is wrong out there.

    `str()` is the sentence the model reads and may repeat to him, and it is
    composed from the address and the channel that were tried - never from
    the class of the exception that noticed the failure (#93). That
    exception is kept on `.raw`, because its class and its own text are the
    delivery ledger's fact and the trace's: his sentence and the record have
    two different readers, and neither gets the other's words.
    """

    def __init__(self, said: str, raw: BaseException | None = None):
        super().__init__(said)
        self.raw = raw


def raw_of(e: BaseException) -> BaseException:
    """The failure the channel actually hit, not the wrapper carrying its
    sentence."""
    return getattr(e, "raw", None) or e


def raw_failure(e: BaseException) -> str:
    """The class and the text of what actually failed, for the ledger row.

    The one place that shape is written, so a row reads the same whether the
    channel refused in its own words or raised raw.
    """
    raw = raw_of(e)
    return f"{type(raw).__name__}: {raw}"[:200]


def why_not_sent(e: BaseException) -> str:
    """What he reads as the reason: a sentence about the world, or none.

    An exception that never became a SendFailed carries no sentence about
    the world, so it is not repeated as if it did: the send did not go, the
    row has the detail, and that is the whole of what is known.
    """
    if isinstance(e, SendFailed):
        return str(e)
    return "it did not go, and the reason is in the delivery ledger"


def _telegram_says(e: BaseException) -> str:
    """Why Telegram did not take it, in the terms of what is wrong there.

    The Bot API answers with a machine's sentence - a dict of ok, error_code
    and description, or "Forbidden: bot was blocked by the user" - so the
    failures it names are said plainly and anything else is admitted rather
    than repeated (#93). "invalid literal for int() with base 10" is a fact
    about this program, not about his evening.
    """
    from .telegram import NEVER_LEFT_SIGNS, classify_send_error
    said = str(e or "").lower()
    if "chat not found" in said:
        return ("Telegram does not know that chat, so the id on their record "
                "is wrong or the chat is gone")
    if "blocked" in said:
        return ("they have blocked the bot, so nothing reaches them on "
                "Telegram until they unblock it")
    if "can't initiate" in said or "cant initiate" in said:
        return ("they have never started a chat with the bot, so it cannot "
                "write to them first")
    if "deactivated" in said:
        return "that Telegram account is deactivated"
    if "not enough rights" in said or "chat_write_forbidden" in said:
        return "the bot is not allowed to post in that chat"
    if "nothing to send" in said:
        return "there were no words to send"
    kind, wait = classify_send_error(said)
    if kind == "flood":
        return ("Telegram is rate-limiting sends right now"
                + (f" and asked for {int(wait)} seconds" if wait else ""))
    if kind == "reconnect":
        return "the connection to Telegram dropped before the message went"
    if kind == "dead":
        return "Telegram refused that chat"
    if any(sign in said for sign in NEVER_LEFT_SIGNS):
        return "the box could not reach Telegram"
    return "Telegram refused it for a reason this box does not recognise"


async def _telegram(app, address: str, words: str):
    """Telegram is the one running gateway in this build.

    The chat id is parsed here rather than inside the call, so a record whose
    id is not a number is refused in words about the record (#93): int()'s
    own ValueError was what he read, and the class and text of it belong in
    the ledger row, which send_person writes from `.raw`.
    """
    try:
        chat_id = int(str(address).strip())
    except ValueError as e:
        raise SendFailed("the chat id on their record is not a number",
                         raw=e) from None
    try:
        return await app.tg.send_to(chat_id, words)
    except Exception as e:            # noqa: BLE001 - said, not handed on raw
        raise SendFailed(_telegram_says(e), raw=e) from None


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
        raise SendFailed("WhatsApp is not set up on this box",
                         raw=RuntimeError("WhatsApp is not set up on this box"))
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
    """Hand the words to the channel. A channel that cannot send raises.

    Whatever goes wrong comes back as a SendFailed: its sentence is what he
    reads, its `.raw` is the ledger row and the trace. A channel that raises
    past its own words - a new entry, or a bug in one - still gets a sentence
    about the channel rather than an exception handed to the model (#93).
    """
    ch = CHANNELS.get(str(channel))
    if not ch:
        raise SendFailed(f"there is no {channel} channel on this box",
                         raw=RuntimeError(f"no {channel} channel"))
    try:
        return await ch["send"](app, address, words)
    except SendFailed:
        raise
    except Exception as e:            # noqa: BLE001 - a channel raised raw
        raise SendFailed(
            f"{ch.get('name') or channel} did not take it, and the reason is "
            "in the delivery ledger", raw=e) from None
