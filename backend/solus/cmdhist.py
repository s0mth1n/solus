"""What was run for him, what was refused, and how to repeat one.

A command goes through a card, a background job or a worker and then there
is no list of it anywhere he can read. This keeps one: the recent commands
in his words, what each did to what, and whether it ran. A refused or
blocked command is in the list too, marked as not run, so "what have you
run" has a complete answer rather than only the successes.

Two rules the record keeps:
  - a secret in a command is redacted on the way in, so the record never
    holds a credential;
  - a command whose secret was redacted is never replayed. Replaying the
    redacted text would run something he never approved.

Bounded the same way the daily rollup is: the recent list is capped, and
per-day counts are kept for KEEP_DAYS and then dropped.
"""
from __future__ import annotations

import json
import os
import re
import time

KEEP = 50               # commands kept in full
KEEP_DAYS = 30          # days of counts kept, like rollup.KEEP_DAYS

_P = "cmdhist:recent"
_D = "cmdhist:days"

RAN, FAILED, REFUSED, BLOCKED, NOT_RUN = (
    "ran", "failed", "refused", "blocked", "not run")

_SECRETS = [
    # tokens that are recognisable by their own shape
    re.compile(r"\b(gh[pousr]_[A-Za-z0-9_]{10,})"),
    re.compile(r"\b(github_pat_[A-Za-z0-9_]{10,})"),
    re.compile(r"\b(sk-[A-Za-z0-9_-]{16,})"),
    re.compile(r"\b(AKIA[0-9A-Z]{16})\b"),
    re.compile(r"\b(xox[baprs]-[A-Za-z0-9-]{10,})"),
    re.compile(r"\b(eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]+)"),
    # a named secret and its value, in the spellings that turn up in pastes
    re.compile(r"(?i)\b((?:password|passwd|pwd|token|secret|api[_-]?key|"
               r"access[_-]?key|private[_-]?key)\s*[=:]\s*)"
               r"('[^']*'|\"[^\"]*\"|\S+)"),
    re.compile(r"(?i)(--?(?:password|passwd|token|secret|api-key|apikey)"
               r"[= ])(\S+)"),
    re.compile(r"(?i)(\bBearer\s+)(\S+)"),
    # credentials inside a URL
    re.compile(r"(\b\w+://[^/\s:@]+:)([^/\s@]+)(@)"),
]


def redact(command: str) -> tuple:
    """(text, was_redacted). Every value is replaced, never partly kept."""
    text = command or ""
    hit = False
    for rx in _SECRETS:
        def _sub(m, rx=rx):
            nonlocal hit
            hit = True
            if rx.groups >= 3 and m.lastindex and m.lastindex >= 3:
                return m.group(1) + "<redacted>" + m.group(m.lastindex)
            if rx.groups >= 2 and m.lastindex and m.lastindex >= 2:
                return m.group(1) + "<redacted>"
            return "<redacted>"
        text = rx.sub(_sub, text)
    return text, hit


def _day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _load(store) -> list:
    try:
        rows = json.loads(store.kv_get(_P) or "[]")
    except (ValueError, TypeError):
        return []
    return [r for r in rows if isinstance(r, dict)][:KEEP]


def _bump(store, outcome: str, ts: float) -> None:
    """Per-day counts, pruned to KEEP_DAYS: the record shrinks, the shape of
    the week survives."""
    try:
        days = json.loads(store.kv_get(_D) or "{}")
    except (ValueError, TypeError):
        days = {}
    if not isinstance(days, dict):
        days = {}
    d = days.setdefault(_day(ts), {"ran": 0, "not_run": 0})
    key = "not_run" if outcome in (REFUSED, BLOCKED, NOT_RUN) else "ran"
    d[key] = int(d.get(key, 0)) + 1
    cutoff = _day(ts - KEEP_DAYS * 86400)
    days = {k: v for k, v in days.items() if k >= cutoff}
    store.kv_set(_D, json.dumps(days))


def record(store, command: str, data_dir: str = "", outcome: str = RAN,
           detail: str = "", source: str = "", when: float | None = None,
           said: str = "") -> dict:
    """Add one command to the record. Returns the row as stored.

    `command` is redacted before it is stored: the record never holds a
    credential, and a row that had one is marked so it can never be replayed.
    """
    from . import effect
    ts = float(when if when is not None else time.time())
    text, had_secret = redact(command)
    if not said:
        try:
            said = effect.describe(text, data_dir) or ""
        except Exception:                    # noqa: BLE001 - a record, not state
            said = ""
    rows = _load(store)
    row = {"id": (rows[0]["id"] + 1) if rows else 1,
           "ts": ts, "text": text, "said": said, "outcome": outcome,
           "detail": (detail or "")[:300], "source": source or "",
           "redacted": had_secret}
    rows.insert(0, row)
    store.kv_set(_P, json.dumps(rows[:KEEP]))
    _bump(store, outcome, ts)
    return row


def recent(store, n: int = 10) -> list:
    return _load(store)[:max(0, int(n))]


def find(store, ref: str = "") -> dict | None:
    """A row by id, or the newest when ref is empty, "that" or "last"."""
    rows = _load(store)
    if not rows:
        return None
    r = (ref or "").strip().lower()
    if r in ("", "that", "last", "the last one", "it", "again"):
        return rows[0]
    if r.isdigit():
        # a number is the position in the list he was shown: 1 is newest
        i = int(r) - 1
        if 0 <= i < len(rows):
            return rows[i]
        for row in rows:                     # else the stored id
            if int(row.get("id", -1)) == int(r):
                return row
    for row in rows:
        if str(row.get("id")) == r:
            return row
    return None


def replay(store, ref: str = "", data_dir: str = "") -> tuple:
    """(exact command, error). The exact text from the record, or an error
    explaining why it cannot be repeated - never a repaired command."""
    row = find(store, ref)
    if row is None:
        return "", "There is nothing in the record to repeat yet."
    if row.get("redacted"):
        return "", ("That command had a secret in it, so what I kept is "
                    "redacted and I cannot repeat it safely. Give me the "
                    "command again with the secret in it and I will run that.")
    if row.get("outcome") in (REFUSED, BLOCKED, NOT_RUN):
        pass            # still repeatable: he may want to approve it now
    return row["text"], ""


def _when(ts: float) -> str:
    return time.strftime("%H:%M", time.localtime(ts))


def render(store, n: int = 10) -> str:
    """The list in his words. Empty is an answer, not an error."""
    rows = recent(store, n)
    if not rows:
        return ("Nothing has been run yet, so there is nothing to show. "
                "Commands go in here as they are run or refused.")
    lines = []
    for i, r in enumerate(rows, 1):
        said = r.get("said") or "ran a command"
        state = {"ran": "ran", "failed": "failed",
                 "refused": "you said no, not run",
                 "blocked": "refused, not run",
                 "not run": "not run"}.get(r.get("outcome"), r.get("outcome"))
        line = "%d. %s - %s" % (i, said, state)
        if r.get("detail"):
            line += " (%s)" % r["detail"]
        if r.get("redacted"):
            line += " [a secret in it is redacted]"
        line += "\n   %s" % _when(r.get("ts") or 0)
        lines.append(line)
    return "\n".join(lines)


def days(store) -> dict:
    """Per-day counts, newest first. Bounded to KEEP_DAYS."""
    try:
        d = json.loads(store.kv_get(_D) or "{}")
    except (ValueError, TypeError):
        d = {}
    return dict(sorted((d or {}).items(), reverse=True)) if isinstance(d, dict) \
        else {}
