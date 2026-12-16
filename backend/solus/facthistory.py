"""What a fact says now, and what it used to say.

The store has kept every retired row with superseded_by and valid_to since
long before tonight, and since 12-16 the audit names the rule that retired it.
None of that reaches him: recall returns live rows only, so a correction is
invisible unless he remembers saying the first thing. "What did I say before
about the shoot" had no answer.

This reads the chain: the live row, then each row it replaced, newest first,
with the day it stopped being live and the rule that decided it.
"""
from __future__ import annotations

import time


def _words(topic: str) -> list:
    return [w for w in str(topic or "").lower().split() if len(w) > 2]


def _rule_for(store, old_id: int, new_id: int) -> str:
    """The audit action that retired `old_id` in favour of `new_id`."""
    try:
        rows = store.db.execute(
            "SELECT action, detail FROM audit WHERE action LIKE 'day_fact_%'"
            " OR action LIKE 'row_replaced_%' ORDER BY id DESC LIMIT 200"
        ).fetchall()
    except Exception:                      # noqa: BLE001 - older db
        return ""
    for r in rows:
        detail = r["detail"] or ""
        if ("old=%d " % int(old_id)) in detail and \
                ("new=%d" % int(new_id)) in detail:
            return r["action"] or ""
    return ""


def _when(ts) -> str:
    try:
        return time.strftime("%-d %b", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return ""


def chains(store, topic: str, limit: int = 4) -> list:
    """Each live fact matching the topic, with the rows it replaced."""
    words = _words(topic)
    if not words:
        return []
    live = [r for r in store.db.execute(
        "SELECT id, text, ts FROM memory WHERE superseded_by IS NULL"
        " ORDER BY id DESC LIMIT 200").fetchall()
        if all(w in (r["text"] or "").lower() for w in words)]
    out = []
    for row in live[:limit]:
        before = []
        cur = row["id"]
        for _ in range(8):                 # a chain, not a loop
            prev = store.db.execute(
                "SELECT id, text, valid_to FROM memory WHERE superseded_by=?"
                " ORDER BY id DESC LIMIT 1", (int(cur),)).fetchone()
            if not prev:
                break
            before.append({"text": prev["text"],
                           "when": _when(prev["valid_to"]),
                           "rule": _rule_for(store, prev["id"], cur)})
            cur = prev["id"]
        out.append({"now": row["text"], "since": _when(row["ts"]),
                    "before": before})
    return out


def render(rows: list, topic: str) -> str:
    if not rows:
        return "Nothing stored matches %r, so there is no history to show." % (
            topic,)
    lines = []
    for got in rows:
        lines.append('"%s" - now.' % got["now"])
        for b in got["before"]:
            when = (" on %s" % b["when"]) if b["when"] else ""
            rule = (" (%s)" % b["rule"]) if b["rule"] else ""
            lines.append('  before that: "%s"%s%s' % (b["text"], when, rule))
    return "\n".join(lines)
