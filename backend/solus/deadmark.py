"""One record for "this address will not take a message", shared by every door.

WHY THIS MODULE EXISTS (row 12). The Telegram door grew the mark first: a
permanent failure ("403 chat not found") is written once, the reason is kept
with it, a send to a marked address costs one attempt instead of the retry
budget, a flush refuses to retry it, and the next send that gets through
clears it. Then the WhatsApp door grew its own copy - a different key, no
reason, rewritten on every failure - which is exactly how two copies of one
rule drift apart.

So the record lives here, once, parameterised by the key and the address it is
about. Each door keeps its own key ("tg_dead_target", "wa_dead_target") so an
existing mark stays readable, and both go through these calls.

THE KEY CARRIES THE ADDRESS (row 12, last piece). One record per bare key was
wrong the moment a door had two addresses - two Telegram chats on one store -
and the gate built exactly that case: chat 1 and chat 2 both failing gave
alternating writes, chat 1 ended up unmarked while chat 2 held the record, and
whichever wrote last was the only one /deliveries could see. That is the same
"the timestamp moves on every send" defect this record removed within one
address, one level out. So the key is "<bare>:<who>" and two addresses cannot
touch each other's record. An empty address is still refused outright: a mark
with no address would match every address and silence the lot.

The two properties that matter, both learned the hard way:
  * THE FIRST DEATH IS THE ONE RECORDED. Writing on every failure moves the
    timestamp, and "marked dead since <when>" then means "as of the last
    attempt", which is a counter with a timestamp on it rather than a mark.
  * THE REASON IS PART OF THE MARK. "Your chat is marked dead" is not
    something he can act on; "403 chat not found" is.
"""
from __future__ import annotations

import json
import time


def _qualified(key: str, who) -> str:
    return f"{key}:{who}"


def _read(store, name: str) -> dict:
    try:
        raw = store.kv_get(name, "") or ""
    except Exception:                      # noqa: BLE001 - unreadable is unmarked
        return {}
    if not raw:
        return {}
    try:
        rec = json.loads(raw)
    except Exception:                      # noqa: BLE001
        return {}
    return rec if isinstance(rec, dict) else {}


def _legacy(store, key: str, who) -> dict:
    """A mark written before the key carried its address.

    Read once, so an upgrade does not silently un-mark an address that is
    still dead; clear() removes it too, so the old record does not outlive the
    send that proved the address works.
    """
    rec = _read(store, key)
    if str(rec.get("who") or rec.get("chat_id") or rec.get("to") or "") \
            != str(who):
        return {}
    return rec


def info(store, key: str, who) -> dict:
    """The mark as he would read it: {who, ts, why}, or {} when not marked."""
    if store is None or who in (None, ""):
        return {}
    rec = _read(store, _qualified(key, who)) or _legacy(store, key, who)
    if not rec:
        return {}
    return {"who": str(who), "ts": float(rec.get("ts") or 0.0),
            "why": str(rec.get("why") or "")}


def marked(store, key: str, who) -> bool:
    return bool(info(store, key, who))


def mark(store, key: str, who, why: str = "") -> bool:
    """Write the mark for THIS address, once. True when this call wrote it.

    A second failure for the same address writes nothing and keeps the first
    timestamp, so a deliberate re-check after a cleared mark still records
    (the mark is gone by then) while a stream of failures does not move it.
    Another address is another key and cannot touch this one.
    """
    if store is None or who in (None, ""):
        return False
    if marked(store, key, who):
        return False
    try:
        store.kv_set(_qualified(key, who), json.dumps(
            {"who": str(who), "ts": time.time(), "why": str(why or "")[:200]}))
        return True
    except Exception:                      # noqa: BLE001 - never block a send
        return False


def clear(store, key: str, who) -> None:
    """A send that worked proves the address is reachable again."""
    if store is None or who in (None, ""):
        return
    try:
        if _read(store, _qualified(key, who)):
            store.kv_set(_qualified(key, who), "{}")
        if _legacy(store, key, who):
            store.kv_set(key, "{}")
    except Exception:                      # noqa: BLE001
        pass


def line(store, key: str, who, fmt_time) -> str:
    """The sentence for the chat, or "". fmt_time(ts) is the owner's clock."""
    rec = info(store, key, who)
    if not rec:
        return ""
    when = fmt_time(rec["ts"]) if rec.get("ts") else "earlier"
    why = rec.get("why") or ""
    return (f"marked dead since {when}"
            + (f" ({why[:120]})" if why else "")
            + ". Nothing is being retried to it, and new messages are not "
              "queued for it. The mark clears itself the next time a message "
              "gets through.")
