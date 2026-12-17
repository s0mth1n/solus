"""Open schedule incidents, in the two places he will meet them (row 41).

The ledger landed with the port; a record nobody can see is not a record he
can act on. So: one command that prints the open ones, and one line in the
weekly digest - only when there is something to say, because a summary of
nothing is a message he has to read for nothing.

Small on purpose. No dashboard, no filters, no history view: the open
incidents, their type, when each was last seen, and whether he has already
acknowledged it. Acknowledging is the one action, and it is what makes an
acknowledged incident stay quiet in the ledger (store.incident_ack).
"""
from __future__ import annotations

#: how many are printed before the rest are counted
SHOWN = 10


def _when(store, ts: float, tz) -> str:
    from .agent import _owner_str
    return _owner_str(_Tz(tz), ts, "%a %d %b %H:%M")


class _Tz:
    """The tiny cfg-shaped object _owner_str reads."""

    def __init__(self, tz):
        self.timezone = tz


def lines(store, tz=None, now: float | None = None) -> list:
    """The open incidents, newest first, one line each."""
    rows = store.incidents(state="detected")
    out = []
    for r in rows[:SHOWN]:
        job = store.schedule_get(int(r["schedule_id"]))
        what = (str(job["text"])[:40] if job else f"job #{r['schedule_id']}")
        seen = _when(store, float(r["last_seen"]), tz)
        state = "acknowledged" if r["acked"] else "open"
        out.append(f"#{r['id']} {r['failure_type']}, last seen {seen}, "
                   f"{state}: {what} - {str(r['error'])[:80]}")
    rest = len(rows) - len(out)
    if rest > 0:
        out.append(f"and {rest} more")
    return out


def summary(store) -> str:
    """One line for a digest, or "" when nothing is open."""
    n = len(store.incidents(state="detected"))
    if not n:
        return ""
    return (f"{n} scheduled job failure{'s' if n != 1 else ''} still open; "
            "/incidents lists them.")
