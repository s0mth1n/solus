"""What it learned in a period, in the words he used.

He asks "what did you learn last month" and gets the facts, notes and
commitments from that time, newest first, each with his own words and where
it came from. A fact that was later corrected is shown as corrected and
names what replaced it - the retired value itself is not repeated, only its
retirement line. A period with nothing in it says so; it never falls back to
the nearest thing, because a plausible answer from the wrong month is worse
than an empty one.

The answer is bounded: it says how many entries there are and how many it
left out.
"""
from __future__ import annotations

import time

from . import decay, export, redact

LIMIT = 40


def _safe(text: str) -> str:
    """Mark what looks like a credential by name, and fall back to the
    store's own scrubber for anything else it holds as a secret."""
    raw = str(text or "")
    marked = export.redactions(raw)[0]
    return marked if marked != raw else redact.redact(raw)


def _day(ts) -> str:
    try:
        ts = float(ts or 0)
    except (TypeError, ValueError):
        return "no date"
    from .dates import owner_day
    # HIS DAY (main 12-16): a timeline entry's date is the day he lived it
    return owner_day(ts) if ts > 0 else "no date"


def period(st, text: str, now: float):
    """-> (start, end, label) for what he asked, or None."""
    text = str(text or "").strip()
    if not text:
        return None
    win = st._time_window(text, now)
    if win:
        return win[0], win[1], text
    m = __import__("re").search(r"(\d{4})-(\d{2})(?:-(\d{2}))?", text)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        start = time.mktime((y, mo, 1, 0, 0, 0, 0, 0, -1))
        if m.group(3):
            start = time.mktime((y, mo, int(m.group(3)), 0, 0, 0, 0, 0, -1))
            return start, start + 86400, text
        nxt = time.mktime((y + (mo == 12), 1 if mo == 12 else mo + 1, 1,
                           0, 0, 0, 0, 0, -1))
        return start, nxt, text
    return None


def learned(st, text: str = "", now: float | None = None,
            limit: int = LIMIT) -> dict:
    """-> {period, entries, total, shown, left_out, empty, text}."""
    now = time.time() if now is None else now
    p = period(st, text or "last month", now)
    if p is None:
        return {"ok": False, "why": f"I cannot read {text!r} as a period",
                "entries": [], "text": ""}
    start, end, label = p
    rows = []
    try:
        rows = st.db.execute(
            "SELECT id, kind, text, ts, source, source_message_id, "
            "superseded_by, valid_to FROM memory "
            "WHERE ts >= ? AND ts <= ? ORDER BY ts DESC, id DESC",
            (start, end)).fetchall()
    except Exception:                                  # noqa: BLE001
        rows = []
    commits = []
    try:
        commits = st.db.execute(
            "SELECT text, due, status, created_at, origin FROM commitments "
            "WHERE created_at >= ? AND created_at <= ? "
            "ORDER BY created_at DESC", (start, end)).fetchall()
    except Exception:                                  # noqa: BLE001
        commits = []

    entries = []
    for r in rows:
        row = {"kind": r["kind"], "ts": r["ts"],
               "when": _day(r["ts"]),
               "text": _safe(r["text"]),
               "source": r["source"], "message": r["source_message_id"],
               "corrected": bool(r["superseded_by"]),
               "corrected_on": None, "replaced_by": None}
        if r["superseded_by"]:
            # the retired value is not repeated: its line says it was
            # replaced, and names what replaced it
            row["corrected_on"] = _day(r["valid_to"] or 0)
            try:
                new = st.db.execute(
                    "SELECT text, ts FROM memory WHERE id=?",
                    (int(r["superseded_by"]),)).fetchone()
            except Exception:                          # noqa: BLE001
                new = None
            if new is not None:
                row["replaced_by"] = _safe(new["text"])
                row["replaced_on"] = _day(new["ts"])
        entries.append(row)
    for c in commits:
        entries.append({"kind": "commitment", "ts": c["created_at"],
                        "when": _day(c["created_at"]),
                        "text": _safe(c["text"]),
                        "source": c["origin"], "message": None,
                        "corrected": False, "due": _day(c["due"])
                        if c["due"] else None,
                        "status": c["status"]})
    entries.sort(key=lambda e: -(float(e["ts"] or 0)))
    total = len(entries)
    shown = entries[:int(limit)]
    return {"ok": True, "start": start, "end": end, "label": label,
            "entries": shown, "total": total, "shown": len(shown),
            "left_out": max(0, total - len(shown)),
            "empty": total == 0}


def render(res: dict, limit: int = LIMIT) -> str:
    """The answer he reads: newest first, bounded, and honest when empty."""
    if not res.get("ok"):
        return "error: " + str(res.get("why") or "unknown period")
    span = f"{_day(res['start'])} to {_day(res['end'])}"
    if res["empty"]:
        return (f"nothing was learned between {span} ({res['label']}): no "
                f"facts, notes or commitments from that time. I looked at "
                f"facts, notes and commitments only, and I did not reach for "
                f"the nearest thing instead.")
    out = [f"what I learned between {span} ({res['label']}), newest first:"]
    for e in res["entries"]:
        where = []
        if e.get("source"):
            where.append("from " + str(e["source"]))
        if e.get("message"):
            where.append(f"message #{e['message']}")
        tail = (" (" + ", ".join(where) + ")") if where else ""
        if e.get("corrected"):
            out.append(f"- {e['when']} [{e['kind']}] {e['text']}"
                       + tail
                       + f" - corrected {e.get('corrected_on') or ''}: "
                         f"replaced by {e.get('replaced_by') or 'a later value'}")
        elif e.get("kind") == "commitment":
            out.append(f"- {e['when']} [commitment] {e['text']}"
                       + (f", due {e['due']}" if e.get("due") else "")
                       + f" ({e.get('status')})")
        else:
            out.append(f"- {e['when']} [{e['kind']}] {e['text']}" + tail)
    if res["left_out"]:
        out.append(f"showing {res['shown']} of {res['total']}; "
                   f"{res['left_out']} older entries were left out.")
    else:
        out.append(f"{res['total']} entries, none left out.")
    return "\n".join(out)
