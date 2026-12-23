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
import time

CURRENT: contextvars.ContextVar = contextvars.ContextVar("solus_group",
                                                         default=None)

# "solus, ..." / "hey solus ..." / "ok solus ..." at the start of a message
_ADDRESS = re.compile(r"(?i)^\s*(?:hey|hi|ok|okay)?[,\s]*(?:stick|solus)\b[,\s:,-]*")
_QUESTION = re.compile(
    r"(?i)(\?\s*$|^\s*(?:what|when|where|who|why|how|which|can|could|do|"
    r"does|did|is|are|will|would|should|any)\b)")


def current() -> dict | None:
    """The group this turn belongs to, or None in his own chat."""
    return CURRENT.get()


def set_current(chat_id: int, owner: bool, from_id=None,
                from_name: str = ""):
    """Mark this turn as a group turn. Returns the token to reset with.

    A turn sets this inside its own task, so it never leaks into the next
    turn. Callers outside a task (tests) should reset with the token.
    """
    return CURRENT.set({"chat_id": int(chat_id), "owner": bool(owner),
                        "from_id": int(from_id or 0),
                        "from_name": str(from_name or "")})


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
        row = store.group_get(cid) or {}
    if row.get("left_at"):
        return {"mode": "off", "line": "", "owner": False, "why": "left"}
    owner = owner_id is not None and sender_id == owner_id
    if owner and not row.get("owner_present"):
        # he spoke here: the group is his now (still off until he enables it)
        store.group_owner_here(cid)
        row = store.group_get(cid) or row
    if not is_his(row):
        # a group he is not in: silence for everyone, whatever is asked
        return {"mode": "off", "line": "", "owner": False, "why": "not his"}
    if not row.get("enabled"):
        return {"mode": "off", "line": "", "owner": False,
                "why": "not enabled"}
    if not owner and not may_trigger(row, sender_id):
        if addressed(text, mentioned=mentioned, reply_to_bot=reply_to_bot):
            return {"mode": "refuse", "owner": False,
                    "line": ("I only take instructions from my owner in this "
                             "group. Nothing was run, fetched or saved.")}
        return {"mode": "silent", "line": "", "owner": False}
    if not addressed(text, mentioned=mentioned, reply_to_bot=reply_to_bot):
        return {"mode": "silent", "line": "", "owner": False}
    return {"mode": "answer", "line": "", "owner": owner}


# ---- a group he is not in ------------------------------------------------
#
# Telegram never tells a bot who else is in a group, so "his" is decided from
# the evidence it has: he added the bot, or he has spoken there. Anything else
# is a group he is not known to be in, and it does nothing there for anyone -
# no memory, no notes, no tools, no sends, no answering as him - and tells him
# once, with the name and who added it.


def voice_replies(row: dict) -> bool:
    """Does this group get voice back? Text is the default everywhere."""
    return bool(row and row.get("voice_replies"))


def set_voice(store, chat_id: int, on: bool) -> dict:
    store.group_set_voice(int(chat_id), bool(on))
    return store.group_get(int(chat_id)) or {}


def may_answer_voice(store, chat_id, sender_id, owner_id=None) -> bool:
    """A voice note in a group is addressed to it when the group is his and
    enabled and the sender may trigger it: there is no text to match a
    mention against, so this is the whole test."""
    row = store.group_get(int(chat_id)) if chat_id else None
    if not row or not is_his(row) or not row.get("enabled"):
        return False
    if owner_id is not None and sender_id == owner_id:
        return True
    return may_trigger(row, sender_id)


def is_his(row: dict) -> bool:
    return bool(row and row.get("owner_present"))


def state_of(row: dict) -> dict:
    """Where this group stands for him, and the one line that says why."""
    if not row:
        return {"state": "unknown", "line": "Not a group it knows."}
    title = row.get("title") or "That group"
    if row.get("left_at"):
        return {"state": "left", "line": f"Left {title}."}
    if not is_his(row):
        who = row.get("invited_by_name") or "someone"
        return {"state": "not_his",
                "line": (f"{title}: he is not in it ({who} added me). I stay "
                         f"silent there - say leave {title} and I will go.")}
    if not row.get("enabled"):
        return {"state": "off",
                "line": (f"{title}: off. He has not enabled it, so I stay "
                         "silent there.")}
    return {"state": "on", "line": f"{title}: on."}


def state_lines(store) -> str:
    rows = store.groups_all()
    if not rows:
        return "No groups yet."
    return "\n".join("- " + state_of(r)["line"] for r in rows)


def note_invite(store, chat_id: int, title: str = "", by_id=None,
                by_name: str = "", owner_added: bool = False) -> dict:
    """The bot was added somewhere. Returns what to tell him, if anything."""
    store.group_upsert(int(chat_id), title=title, enabled=False)
    store.group_invited(int(chat_id), by_id=by_id, by_name=by_name,
                        owner_present=owner_added)
    row = store.group_get(int(chat_id)) or {}
    if is_his(row):
        return {"tell": ""}          # he added it: no notice needed
    if row.get("told_at"):
        return {"tell": ""}          # told once, never again
    store.group_told(int(chat_id))
    who = by_name or (f"user {by_id}" if by_id else "someone")
    name = title or "a group"
    return {"tell": (f'I was added to "{name}" by {who}, and you are not in '
                     "it. I am staying silent there and will not keep "
                     f'anything from it. Say "leave {name}" if you want me '
                     "out.")}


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
    # enabling it himself is also him saying he is in it
    store.group_owner_here(int(chat_id))
    return store.group_get(int(chat_id)) or {}


def disable(store, chat_id: int) -> dict:
    store.group_upsert(int(chat_id), enabled=False)
    return store.group_get(int(chat_id)) or {}


# ---- the history it was present for, and the digest over it -------------
#
# The digest is built here, from rows, not composed by a model: a decision is
# quoted from the message that made it, with the speaker and the time, and a
# quiet stretch is a quiet stretch in the record. Three plain rules:
#   decided   a line that reads as settled ("let's", "we'll", "decided",
#             "booked", "confirmed", "agreed", "final", "settled")
#   asked     a question or a request from someone else that the window
#             handled ("?", "can you", "could you", "please", "need you")
#   open      a question from someone else that nothing later answered
DECIDED = re.compile(
    r"(?i)\b(let'?s|let us|we'?ll|we will|decided|decide on|final|booked|"
    r"confirmed|agreed|settled|locked in|it'?s on)\b")
ASKED = re.compile(
    r"(?i)(\?\s*$|\b(?:can|could|would|will)\s+you\b|\bplease\b|"
    r"\bneed you\b|\bare you able\b|\banyone\b)")
GAP_SECONDS = 600


def _clock(ts, local=None) -> str:
    try:
        lt = local(ts) if local else time.localtime(float(ts))
        if hasattr(lt, "strftime"):
            return lt.strftime("%d %b %H:%M")
        return time.strftime("%d %b %H:%M", lt)
    except Exception:
        return "then"


def log(store, chat_id, message_id, from_id, from_name, text, ts=None) -> int:
    """Every group message it was present for, as a row."""
    return store.group_log_add(int(chat_id), message_id, from_id, from_name,
                               text, ts=ts)


def presence_note(store, chat_id, since: float, until: float | None = None,
                  local=None) -> str:
    """Where it was not there, said plainly, from evidence."""
    row = store.group_get(int(chat_id)) or {}
    first = row.get("first_seen")
    bits = []
    if first and float(first) > float(since) + 1:
        bits.append(f"I was only in this chat from {_clock(first, local)}, "
                    "so anything before that I did not see.")
    beats = store.presence_between(since, until)
    gaps = [(a, b) for a, b in zip(beats, beats[1:]) if b - a > GAP_SECONDS]
    for a, b in gaps[:2]:
        bits.append(f"I was not connected {_clock(a, local)} to "
                    f"{_clock(b, local)}, so I may have missed what was said "
                    "then.")
    return " ".join(bits)


def _answered(rows, i) -> bool:
    """Did anything later in the window settle or answer this line?"""
    who = int(rows[i].get("from_id") or 0)
    for later in rows[i + 1:]:
        if int(later.get("from_id") or 0) == who:
            continue
        text = str(later.get("text") or "")
        if DECIDED.search(text) or not ASKED.search(text):
            return True
    return False


def digest(store, chat_id, since: float, until: float | None = None,
           owner_id=None, local=None) -> dict:
    """What was decided, what was asked of him, what is still open - in that
    order, each quoted from the message that said it."""
    rows = store.group_log_since(int(chat_id), since, until)
    decided, asked, still_open = [], [], []
    for i, r in enumerate(rows):
        text = str(r.get("text") or "").strip()
        if not text:
            continue
        if int(r.get("from_id") or 0) == int(owner_id or -1):
            continue                      # his own lines are not news
        item = {"text": text[:200],
                "who": str(r.get("from_name") or "someone"),
                "ts": float(r.get("ts") or 0),
                "message_id": r.get("message_id")}
        if DECIDED.search(text):
            decided.append(item)
        elif ASKED.search(text) and _answered(rows, i):
            asked.append(item)            # a request the window handled
        elif ASKED.search(text):
            still_open.append(item)
    row = store.group_get(int(chat_id)) or {}
    return {"chat_id": int(chat_id), "title": row.get("title") or "",
            "since": float(since), "decided": decided[:3], "asked": asked[:3],
            "open": still_open[:3],
            "presence": presence_note(store, chat_id, since, until, local),
            "empty": not (decided or asked or still_open)}


def render(d: dict, local=None) -> str:
    """One short answer: the order is decided, asked, open."""
    title = d.get("title") or "this group"
    head = f"{title}, since {_clock(d.get('since'), local)}."
    if d.get("presence"):
        head += " " + d["presence"]
    if d.get("empty"):
        if d.get("presence"):
            return head + " Nothing was decided, asked of you, or left open."
        return f"Nothing since {_clock(d.get('since'), local)} in {title}."
    lines = [head]
    for key, label in (("decided", "Decided"), ("asked", "Asked of you"),
                       ("open", "Still open")):
        items = d.get(key) or []
        if not items:
            continue
        lines.append(label + ":")
        for it in items:
            lines.append(f'- "{it["text"]}" - {it["who"]}, '
                         f"{_clock(it['ts'], local)}")
    return "\n".join(lines)


# ---- who may change state in a group ------------------------------------
#
# Being allowed to talk to it in a group (the trigger list) grants nothing
# here. This is a separate, named list, and it is empty unless he put someone
# on it himself: with no grant, nobody but him changes anything on his
# account from a group. Nothing in the product creates a grant yet; the guard
# reads the list so that if one ever exists it is a grant and not a guess.


def grant_act(store, chat_id: int, user_ids=()) -> dict:
    """He names the members allowed to change state in this group."""
    who = ",".join(str(int(x)) for x in user_ids or [] if str(x).strip())
    store.group_set_act(int(chat_id), who)
    return store.group_get(int(chat_id)) or {}


def act_granted(row: dict, sender_id) -> bool:
    try:
        who = {int(x) for x in str(row.get("act_granted") or "").split(",")
               if str(x).strip()}
    except (TypeError, ValueError):
        who = set()
    try:
        return int(sender_id) in who
    except (TypeError, ValueError):
        return False


def may_change_state(store, chat_id, sender_id, owner_id=None) -> bool:
    """Only he may act, unless a grant names this sender."""
    try:
        owner = owner_id is not None and int(sender_id) == int(owner_id)
    except (TypeError, ValueError):
        owner = False
    if owner:
        return True
    row = store.group_get(int(chat_id)) if chat_id else None
    return bool(row and act_granted(row, sender_id))


def in_group() -> bool:
    """Is this turn happening inside a group?"""
    return current() is not None


def here() -> int:
    """The chat id of the group this turn is in, or 0."""
    g = current() or {}
    try:
        return int(g.get("chat_id") or 0)
    except (TypeError, ValueError):
        return 0


def is_this_group(chat_id) -> bool:
    """A tool asked about a group: is it the one this turn is in?"""
    try:
        return bool(here()) and int(chat_id) == here()
    except (TypeError, ValueError):
        return False


def remember(store, text: str, source: str = "group", from_id=None,
             from_name: str = "", message_id=None, ts=None) -> int:
    """A note from a group goes to that group's memory, never his."""
    g = current()
    if not g:
        return 0
    return store.group_memory_add(int(g["chat_id"]), text, source=source,
                                  from_id=from_id, from_name=from_name,
                                  message_id=message_id, ts=ts)


# ---- what it kept, and forgetting it ------------------------------------
#
# Forgetting follows the private rules: the row goes, the log line behind it
# goes, and any copy that leaked into his private memory is scrubbed the same
# way private forget scrubs it (the row, its FTS entry, the vault index, the
# vector). The FTS index is rebuilt from the memory table on every start, so
# deleting the row is what makes a reindex come back empty.


def memory_entries(store, chat_id: int) -> list:
    """What it kept from this group, newest first, with who said it."""
    return store.group_memory_all(int(chat_id))


def render_memory(store, chat_id: int, local=None) -> str:
    """The list he can read: each line with when and by whom."""
    row = store.group_get(int(chat_id)) or {}
    title = row.get("title") or "that group"
    rows = memory_entries(store, chat_id)
    if not rows:
        return f"Nothing is kept from {title}."
    lines = [f"Kept from {title}:"]
    for r in rows[:20]:
        who = str(r.get("from_name") or "someone")
        lines.append(f'- #{r["id"]} "{str(r.get("text") or "")[:160]}" - '
                     f"{who}, {_clock(r.get('ts'), local)}")
    if len(rows) > 20:
        lines.append(f"...and {len(rows) - 20} more.")
    return "\n".join(lines)


def _scrub_private(store, text: str) -> int:
    """A copy that reached his private memory goes too, with its index."""
    key = " ".join(str(text or "").split())[:60]
    if not key:
        return 0
    rows = store.db.execute(
        "SELECT id, text FROM memory WHERE text LIKE ?",
        (f"%{key}%",)).fetchall()
    for r in rows:
        store.db.execute(
            "INSERT INTO memory_fts(memory_fts, rowid, text) "
            "VALUES('delete', ?, ?)", (r["id"], r["text"]))
        store.db.execute("DELETE FROM memory WHERE id=?", (r["id"],))
        for fn in (lambda: store.vault_fts_del("memory", str(r["id"])),
                   lambda: store._vec_del(r["id"])):
            try:
                fn()
            except Exception:
                pass
    store.db.commit()
    return len(rows)


def forget_entry(store, chat_id: int, entry_id: int | None = None,
                 text: str = "") -> dict:
    """Forget one thing, and everything derived from it."""
    row = None
    if entry_id:
        row = store.group_memory_get(int(entry_id))
    elif text:
        for cand in memory_entries(store, chat_id):
            if str(text).lower() in str(cand.get("text") or "").lower():
                row = cand
                break
    if not row or int(row.get("chat_id") or 0) != int(chat_id):
        return {"error": "no entry of that group matches, so nothing was "
                         "forgotten"}
    store.group_memory_delete(int(row["id"]))
    log = store.group_log_delete_text(int(chat_id), str(row.get("text") or ""),
                                      message_id=row.get("message_id"))
    private = _scrub_private(store, str(row.get("text") or ""))
    return {"entry": int(row["id"]), "text": str(row.get("text") or ""),
            "log": log, "private": private}


def forget_group(store, chat_id: int) -> dict:
    """Forget everything kept from one group."""
    texts = [str(r.get("text") or "") for r in memory_entries(store, chat_id)]
    for r in store.group_log_since(int(chat_id), 0):
        texts.append(str(r.get("text") or ""))
    got = store.group_forget_all(int(chat_id))
    private = 0
    for t in texts:
        private += _scrub_private(store, t)
    got["private"] = private
    return got


def leave_offer(store, chat_id: int) -> dict:
    """What to offer when it is removed from a group: the count, or nothing
    to offer at all."""
    rows = memory_entries(store, chat_id)
    row = store.group_get(int(chat_id)) or {}
    return {"count": len(rows), "title": row.get("title") or "that group"}


def recall(store, query: str = "", limit: int = 5) -> list:
    """Only this group's notes: a private fact cannot be repeated here
    because the group lane never reads it."""
    g = current()
    if not g:
        return []
    return store.group_memory_search(int(g["chat_id"]), query, limit=limit)
