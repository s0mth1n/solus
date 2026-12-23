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
    quoted as current. Returns what was written; never invents anything.

    THE REPLACEMENT IS MEASURED, NOT ASSUMED (12-19). This wrote the new row
    and then ran a bare `UPDATE memory SET superseded_by` in a try/except that
    swallowed everything, and reported the fact as replaced whatever happened.
    Two live states make that sentence false, and both are the store's own
    rules, bypassed by that UPDATE: a PINNED fact is never retired this way
    (pinned rows are read into every prompt, so after this both values were
    live and the old one was still being used), and a value carrying a day is
    never retired by one that does not (the store asks which day he means
    instead of dropping the day, 12-11). It also skipped the vault index and
    the audit row the store's path writes. The correction now goes through
    store.supersede() and the answer reads the record back with
    store.retired_into(), so the sentence says what happened."""
    now = time.time() if now is None else now
    value = " ".join(str(value or "").split())
    if not value:
        return {"ok": False, "why": "no new value was given"}
    row = None
    try:
        row = store.db.execute(
            "SELECT id, text, ts, kind, pinned FROM memory WHERE id=?",
            (int(fact_id),)).fetchone()
    except Exception:                                  # noqa: BLE001
        row = None
    if row is None:
        return {"ok": False, "why": f"no fact with id {fact_id}"}
    old_text = str(row["text"] if "text" in row.keys() else row[1])
    new_id = store.remember(str(row["kind"] or "fact"), value,
                            source="chat", trust="owner")
    if not new_id:
        # nothing was stored, so there is nothing to replace the old row with
        return {"ok": False,
                "why": ("the new value was not stored, so the old one was "
                        "left exactly as it was")}
    replaced, why = False, ""
    try:
        store.supersede(int(fact_id), int(new_id))
        replaced, why = _outcome(store, row, int(fact_id), int(new_id), value)
    except Exception as e:                             # noqa: BLE001
        why = (str(e)[:120] or "the store did not answer") + \
            " - the new value is on file and the old one is still live"
    st = _state(store)
    e = dict(st.get(str(int(fact_id))) or {})
    e["answered"] = now
    e["new_id"] = new_id
    e["replaced"] = replaced
    st[str(int(fact_id))] = e
    _save(store, st)
    c = decay.classify(value)
    return {"ok": True, "old": old_text, "new": value, "new_id": new_id,
            "class": (c or {}).get("code"),
            "superseded": int(fact_id) if replaced else 0,
            "replaced": replaced, "why": why}


def _outcome(store, row, old_id: int, new_id: int, value: str) -> tuple:
    """(replaced, why) after the store was asked to retire old_id.

    The record decides, not the call: `supersede()` answers "did THIS call
    change a row", which is False for a refusal and False for a row it had
    already retired, and `retired_into()` is the question that tells the two
    apart. When it did not land, the reason is read off the same row so the
    sentence can say which rule kept it (a pinned fact, or a day this value
    would drop)."""
    if store.retired_into(old_id, new_id):
        return True, ""
    return False, _why_not_retired(row, value)


def _why_not_retired(row, value: str) -> str:
    """Why the store kept the old row live, in his terms."""
    try:
        if int(row["pinned"] or 0):
            return ("it is pinned, and a pinned fact is not retired by a "
                    "refresh")
    except (KeyError, IndexError, TypeError, ValueError):
        pass
    try:
        old_text = str(row["text"] if "text" in row.keys() else row[1])
    except (KeyError, IndexError, TypeError, ValueError):
        old_text = ""
    try:
        from .store import date_quality
        if old_text and date_quality(old_text) > date_quality(value):
            return ("it carries a day and this value does not, so I kept "
                    "both instead of dropping the day")
    except Exception:                                  # noqa: BLE001
        pass
    return "the store kept it live"


def text(res: dict) -> str:
    """One line for chat, in his terms.

    A sentence about the replacement prints only in the branch that knows the
    replacement happened (12-19). When it did not, the line says what the
    record shows and what he can do about it."""
    if not res.get("ok"):
        return "not changed: " + str(res.get("why") or "unknown reason")
    if res.get("replaced") is False:
        return (f"kept: {res['new']} - but it does not replace the old value: "
                f"{res.get('why') or 'the store kept it live'}. Both are on "
                "file, so give me the whole value and I will replace it.")
    return (f"kept: {res['new']} - that replaces the old value, and I will "
            f"use this one from now on")
