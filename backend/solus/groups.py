"""A group it is in, without becoming a nuisance.

He adds it to a group of friends or teammates. Everything here exists so that
is not a mistake:

  off until he says so   a group is registered the first time it is seen and
                         stays off. Enabling names the group and who may
                         trigger it, and that list is the only way anyone but
                         him gets an answer.
  addressed only         a mention, a reply to it, or a direct question gets
                         an answer. Anything else is silence, not a reply.
  one refusal            a stranger who addresses it in an enabled group gets
                         one line saying it only takes instructions from him,
                         and nothing else happens: no row, no memory, no task.
  its own memory         what it learns in a group goes to group_memory,
                         never to his private memory, and a group turn reads
                         only that. A private fact does not travel into a
                         group because the group lane cannot see it.
  never as him           nothing is sent out of a group on its own; the
                         outbound tool refuses there, and cards stay in his DM.

The current group rides a ContextVar: each turn runs in its own task, so a
turn's group never leaks into another turn.
"""
from __future__ import annotations

import contextvars
import re

CURRENT: contextvars.ContextVar = contextvars.ContextVar("solus_group",
                                                         default=None)

# "solus, ..." / "hey solus ..." / "ok solus ..." at the start of a message
_ADDRESS = re.compile(r"(?i)^\s*(?:hey|hi|ok|okay)?[,\s]*solus\b[,\s:,-]*")
_QUESTION = re.compile(
    r"(?i)(\?\s*$|^\s*(?:what|when|where|who|why|how|which|can|could|do|"
    r"does|did|is|are|will|would|should|any)\b)")


def current() -> dict | None:
    """The group this turn belongs to, or None in his own chat."""
    return CURRENT.get()


def set_current(chat_id: int, owner: bool):
    """Mark this turn as a group turn. Returns the token to reset with.

    A turn sets this inside its own task, so it never leaks into the next
    turn. Callers outside a task (tests) should reset with the token.
    """
    return CURRENT.set({"chat_id": int(chat_id), "owner": bool(owner)})


def reset(token) -> None:
    try:
        CURRENT.reset(token)
    except Exception:
        CURRENT.set(None)


def strip_address(text: str) -> str:
    return _ADDRESS.sub("", str(text or "")).strip()


def addressed(text: str, mentioned: bool = False,
              reply_to_bot: bool = False) -> bool:
    """Is this message aimed at it?"""
    if mentioned or reply_to_bot:
        return True
    t = str(text or "").strip()
    if not t:
        return False
    if _ADDRESS.match(t):
        return True
    return bool(_QUESTION.search(t))


def gate(store, chat_id, title: str = "", sender_id=None, owner_id=None,
         text: str = "", mentioned: bool = False,
         reply_to_bot: bool = False) -> dict:
    """What to do with one message from a group.

    mode: off (unknown or not enabled, silence), silent (enabled but not
    addressed), refuse (a stranger addressed it), answer (go ahead).
    """
    try:
        cid = int(chat_id)
    except (TypeError, ValueError):
        return {"mode": "off", "line": "", "owner": False}
    row = store.group_get(cid)
    if row is None:
        # seen for the first time: registered, and off until he enables it
        store.group_upsert(cid, title=title, enabled=False)
        return {"mode": "off", "line": "", "owner": False}
    if not row.get("enabled"):
        return {"mode": "off", "line": "", "owner": False}
    owner = owner_id is not None and sender_id == owner_id
    if not owner and not may_trigger(row, sender_id):
        if addressed(text, mentioned=mentioned, reply_to_bot=reply_to_bot):
            return {"mode": "refuse", "owner": False,
                    "line": ("I only take instructions from my owner in this "
                             "group. Nothing was run, fetched or saved.")}
        return {"mode": "silent", "line": "", "owner": False}
    if not addressed(text, mentioned=mentioned, reply_to_bot=reply_to_bot):
        return {"mode": "silent", "line": "", "owner": False}
    return {"mode": "answer", "line": "", "owner": owner}


def may_trigger(row: dict, sender_id) -> bool:
    """Who may trigger it, from the list he set when he enabled the group."""
    try:
        who = {int(x) for x in str(row.get("triggers") or "").split(",")
               if str(x).strip()}
    except (TypeError, ValueError):
        who = set()
    try:
        return int(sender_id) in who
    except (TypeError, ValueError):
        return False


def enable(store, chat_id: int, title: str = "", triggers=()) -> dict:
    """He turns a group on, naming it and who may trigger it."""
    who = ",".join(str(int(x)) for x in triggers or [] if str(x).strip())
    store.group_upsert(int(chat_id), title=title, enabled=True, triggers=who)
    return store.group_get(int(chat_id)) or {}


def disable(store, chat_id: int) -> dict:
    store.group_upsert(int(chat_id), enabled=False)
    return store.group_get(int(chat_id)) or {}


def remember(store, text: str, source: str = "group") -> int:
    """A note from a group goes to that group's memory, never his."""
    g = current()
    if not g:
        return 0
    return store.group_memory_add(int(g["chat_id"]), text, source=source)


def recall(store, query: str = "", limit: int = 5) -> list:
    """Only this group's notes: a private fact cannot be repeated here
    because the group lane never reads it."""
    g = current()
    if not g:
        return []
    return store.group_memory_search(int(g["chat_id"]), query, limit=limit)
