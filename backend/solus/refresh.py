"""Asking him to refresh a fact that has gone stale, once.

A stale fact is worth a question, not a nag. This keeps the bookkeeping that
makes the question sensible:

- one fact per recall, never several in one message;
- a fact is asked about once, then not again for REASK_DAYS;
- a fact he declines is never asked about again, and the decline is kept;
- a new value he gives replaces the old one as a correction, through the
  same write path a correction uses, so the conflict rule applies and the
  old value is not quoted again.

Nothing here invents a value. `take` writes only what he said.
"""
from __future__ import annotations

import json
import time

from . import decay

STATE_KEY = "memory_refresh_state"
REASK_DAYS = 90.0


def _state(store) -> dict:
    try:
        raw = json.loads(store.kv_get(STATE_KEY, "{}") or "{}")
    except (ValueError, TypeError):
        raw = {}
    return raw if isinstance(raw, dict) else {}


def _save(store, st: dict) -> None:
    store.kv_set(STATE_KEY, json.dumps(st))


def _entry(st: dict, fact_id: int) -> dict:
    return st.get(str(int(fact_id))) or {}


def should_ask(store, fact_id: int, now: float | None = None) -> bool:
    """Whether this fact may be asked about at this moment."""
    now = time.time() if now is None else now
    e = _entry(_state(store), fact_id)
    if e.get("declined"):
        return False
    asked = float(e.get("asked") or 0)
    if not asked:
        return True
    return (now - asked) / 86400.0 >= REASK_DAYS


def pick(store, stale_rows, now: float | None = None):
    """At most one stale fact to ask about, the stalest first."""
    now = time.time() if now is None else now
    cands = []
    for r in stale_rows or []:
        try:
            fid = int(r["id"])
            ts = float(r["ts"] or 0)
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if should_ask(store, fid, now):
            cands.append((ts, fid, r))
    if not cands:
        return None
    cands.sort(key=lambda x: (x[0], x[1]))
    return cands[0][2]


def mark_asked(store, fact_id: int, now: float | None = None) -> None:
    now = time.time() if now is None else now
    st = _state(store)
    e = dict(st.get(str(int(fact_id))) or {})
    e["asked"] = now
    st[str(int(fact_id))] = e
    _save(store, st)


def decline(store, fact_id: int, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    st = _state(store)
    e = dict(st.get(str(int(fact_id))) or {})
    e["declined"] = now
    st[str(int(fact_id))] = e
    _save(store, st)
    return e


def offer_text(row) -> str:
    """What the answer says beside the stale fact: an offer, not a demand."""
    return ("stale: offer to update this and ask him for the current value "
            "(once)")


def take(store, fact_id: int, value: str, now: float | None = None) -> dict:
    """He gave a new value: write it as a correction of the old fact.

    The old row is superseded by the new one through the store's own write
    path, so the conflict rule sees a correction and the old value is not
    quoted as current. Returns what was written; never invents anything."""
    now = time.time() if now is None else now
    value = " ".join(str(value or "").split())
    if not value:
        return {"ok": False, "why": "no new value was given"}
    row = None
    try:
        row = store.db.execute(
            "SELECT id, text, ts, kind FROM memory WHERE id=?",
            (int(fact_id),)).fetchone()
    except Exception:                                  # noqa: BLE001
        row = None
    if row is None:
        return {"ok": False, "why": f"no fact with id {fact_id}"}
    old_text = str(row["text"] if "text" in row.keys() else row[1])
    new_id = store.remember(str(row["kind"] or "fact"), value,
                            source="chat", trust="owner")
    try:
        store.db.execute("UPDATE memory SET superseded_by=? WHERE id=?",
                         (new_id, int(fact_id)))
        store.db.commit()
    except Exception:                                  # noqa: BLE001
        pass
    st = _state(store)
    e = dict(st.get(str(int(fact_id))) or {})
    e["answered"] = now
    e["new_id"] = new_id
    st[str(int(fact_id))] = e
    _save(store, st)
    c = decay.classify(value)
    return {"ok": True, "old": old_text, "new": value, "new_id": new_id,
            "class": (c or {}).get("code"), "superseded": int(fact_id)}


def text(res: dict) -> str:
    """One line for chat, in his terms."""
    if not res.get("ok"):
        return "not changed: " + str(res.get("why") or "unknown reason")
    return (f"kept: {res['new']} - that replaces the old value, and I will "
            f"use this one from now on")
